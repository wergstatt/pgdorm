"""Production-source codegraph extraction with 1-hop `FFI_BINDS` resolution."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

from _compat import frozendict
from archmap.paths import REPO_ROOT
from cg_offline import EdgeKind, ExtractedEdge, extract_repository

type ZoneCol = Literal["py", "ffi", "rs"]


@dataclass(frozen=True, kw_only=True, slots=True)
class ComponentSpec:
    label: str
    full: str
    accent: str
    tint: str
    col: ZoneCol
    sublayers: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class ConstellationFile:
    path: str
    comp: str
    sub: str
    domain: str
    symbols: int


@dataclass(frozen=True, kw_only=True, slots=True)
class ConstellationEdge:
    src: str
    tgt: str
    fam: str
    weight: int


@dataclass(frozen=True, kw_only=True, slots=True)
class ConstellationData:
    ffi_binds: int
    unresolved_ffi: int
    files: tuple[ConstellationFile, ...]
    edges: tuple[ConstellationEdge, ...]


# Ordered strictly per the `import-linter` spine in Python and parallel FFI/Rust lanes.
COMPONENTS: frozendict[str, ComponentSpec] = frozendict(
    {
        "py:codegraph": ComponentSpec(
            label="pgdorm.codegraph",
            full="pgdorm.codegraph",
            accent="c-cg",
            tint="t-cg",
            col="py",
            sublayers=("_cli", "_query", "_sync", "_schema", "_extract"),
        ),
        "py:testing": ComponentSpec(
            label="pgdorm.testing",
            full="pgdorm.testing",
            accent="c-test",
            tint="t-test",
            col="py",
        ),
        "py:migrate": ComponentSpec(
            label="pgdorm.migrate",
            full="pgdorm.migrate",
            accent="c-mig",
            tint="t-mig",
            col="py",
            sublayers=("_cli", "_exec", "_plan", "_catalog"),
        ),
        "py:runtime": ComponentSpec(
            label="pgdorm.runtime",
            full="pgdorm.runtime",
            accent="c-rt",
            tint="t-rt",
            col="py",
            sublayers=("_pool", "_exec", "_sql_cov", "_primitives"),
        ),
        "py:query": ComponentSpec(
            label="pgdorm.query",
            full="pgdorm.query",
            accent="c-qry",
            tint="t-qry",
            col="py",
            sublayers=("_compile", "_ast", "_clauses"),
        ),
        "py:model": ComponentSpec(
            label="pgdorm.model",
            full="pgdorm.model",
            accent="c-mod",
            tint="t-mod",
            col="py",
            sublayers=("_schema", "_rules", "_fields", "_expr"),
        ),
        "py:enums": ComponentSpec(
            label="pgdorm.enums",
            full="pgdorm.enums",
            accent="c-enum",
            tint="t-enum",
            col="py",
        ),
        "ffi:ddl": ComponentSpec(
            label="py/ddl",
            full="pgdorm-py/ddl",
            accent="c-ffi",
            tint="t-ffi",
            col="ffi",
        ),
        "ffi:pool": ComponentSpec(
            label="py/pool+tel",
            full="pgdorm-py/pool+telemetry",
            accent="c-ffi",
            tint="t-ffi",
            col="ffi",
        ),
        "ffi:query": ComponentSpec(
            label="py/query+hyd",
            full="pgdorm-py/query+hydrate",
            accent="c-ffi",
            tint="t-ffi",
            col="ffi",
        ),
        "ffi:expr": ComponentSpec(
            label="py/expr+core",
            full="pgdorm-py/expr+convert+errors",
            accent="c-ffi",
            tint="t-ffi",
            col="ffi",
        ),
        "rs:pgdorm-compiler": ComponentSpec(
            label="pgdorm-compiler",
            full="pgdorm-compiler",
            accent="c-comp",
            tint="t-rust",
            col="rs",
            sublayers=("coverage", "ast", "emit", "ddl_ops"),
        ),
        "rs:pgdorm-wire": ComponentSpec(
            label="pgdorm-wire",
            full="pgdorm-wire",
            accent="c-wire",
            tint="t-rust",
            col="rs",
            sublayers=("conn", "pool", "codec", "transport"),
        ),
        "rs:pgdorm-ir": ComponentSpec(
            label="pgdorm-ir",
            full="pgdorm-ir",
            accent="c-ir",
            tint="t-rust",
            col="rs",
            sublayers=("types", "schema", "ident"),
        ),
        "rs:pgdorm-erd": ComponentSpec(
            label="pgdorm-erd",
            full="pgdorm-erd",
            accent="c-erd",
            tint="t-rust",
            col="rs",
        ),
    }
)


def _classify_python_file(parts: list[str]) -> tuple[str, str, str] | None:
    if len(parts) < 3 or parts[1] != "pgdorm":
        return None
    seg = parts[2]
    if seg in ("_pgdorm.pyi", "__init__.py", "typing.py"):
        return None
    if seg == "enums.py":
        return ("py:enums", "enums", "python")
    comp = f"py:{seg}"
    if comp not in COMPONENTS:
        return None
    has_sub = len(parts) >= 4 and parts[3].startswith("_") and not parts[3].endswith(".py")
    return (comp, parts[3] if has_sub else seg, "python")


def _classify_rust_file(parts: list[str]) -> tuple[str, str, str] | None:
    if len(parts) < 4 or parts[2] != "src":
        return None
    if parts[-1] == "tests.rs" or "tests" in parts[3:]:
        return None
    crate = parts[1]
    mod = parts[3].removesuffix(".rs")
    if crate == "pgdorm-py":
        lane = (
            "ffi:ddl"
            if mod == "ddl"
            else "ffi:pool"
            if mod in ("pool", "telemetry")
            else "ffi:query"
            if mod in ("query", "hydrate")
            else "ffi:expr"
        )
        return (lane, mod, "ffi")
    comp = f"rs:{crate}"
    return (comp, mod, "rust") if comp in COMPONENTS else None


def classify_prod_file(path: str) -> tuple[str, str, str] | None:
    """Classify strictly production source files (`python/pgdorm/**` and `crates/*/src/**`)."""
    parts = path.split("/")
    if parts[0] == "python":
        return _classify_python_file(parts)
    if parts[0] == "crates":
        return _classify_rust_file(parts)
    return None


def _iter_python_paths(root: Path) -> list[str]:
    py_dir = root / "python" / "pgdorm"
    if not py_dir.is_dir():
        return []
    return [
        p.relative_to(root).as_posix()
        for p in py_dir.rglob("*")
        if p.is_file() and p.suffix in {".py", ".pyi"}
    ]


def _iter_rust_src_paths(root: Path) -> list[str]:
    crates_dir = root / "crates"
    if not crates_dir.is_dir():
        return []
    out: list[str] = []
    for crate_dir in sorted(crates_dir.iterdir()):
        src_dir = crate_dir / "src"
        if src_dir.is_dir():
            out.extend(p.relative_to(root).as_posix() for p in src_dir.rglob("*.rs") if p.is_file())
    return out


def collect_production_paths(root: Path) -> list[str]:
    """Collect only Python surface, `_pgdorm.pyi`, and Rust `src/` files for fast extraction."""
    return sorted([*_iter_python_paths(root), *_iter_rust_src_paths(root)])


def _build_ffi_map(
    edges: tuple[ExtractedEdge, ...],
    sym_file: dict[str, str],
) -> dict[str, set[str]]:
    stub_to_rust: dict[str, set[str]] = defaultdict(set)
    for e in edges:
        if e.kind_id != EdgeKind.FFI_BINDS:
            continue
        sf = sym_file.get(e.source_key)
        tf = sym_file.get(e.target_key)
        if not sf or not tf:
            continue
        if tf.endswith("_pgdorm.pyi") and sf.startswith("crates/pgdorm-py/src/"):
            stub_to_rust[e.target_key].add(sf)
        elif sf.endswith("_pgdorm.pyi") and tf.startswith("crates/pgdorm-py/src/"):
            stub_to_rust[e.source_key].add(tf)
    return stub_to_rust


def _resolve_stub_targets(
    target_key: str,
    stub_to_rust: dict[str, set[str]],
) -> set[str] | None:
    return stub_to_rust.get(target_key) or stub_to_rust.get(target_key.rsplit(".", 1)[0])


def _edge_family(sd: str, td: str) -> str:
    if "ffi" in (sd, td):
        return "ffi"
    return "rust" if sd == td == "rust" else "python"


def _record_stub_edge(
    sf: str,
    target_key: str,
    stub_to_rust: dict[str, set[str]],
    domains: dict[str, str],
    counts: Counter[tuple[str, str, str]],
) -> int:
    targets = _resolve_stub_targets(target_key, stub_to_rust)
    if not targets:
        return 1
    for rf in targets:
        if rf in domains:
            counts[(sf, rf, "ffi")] += 1
    return 0


def _resolve_edges(
    raw_edges: tuple[ExtractedEdge, ...],
    sym_file: dict[str, str],
    stub_to_rust: dict[str, set[str]],
    domains: dict[str, str],
) -> tuple[tuple[ConstellationEdge, ...], int]:
    counts: Counter[tuple[str, str, str]] = Counter()
    unresolved = 0
    for e in raw_edges:
        if e.kind_id in (EdgeKind.CONTAINS, EdgeKind.FFI_BINDS):
            continue
        sf, tf = sym_file.get(e.source_key), sym_file.get(e.target_key)
        if not sf or not tf or sf == tf or sf not in domains:
            continue
        if tf.endswith("_pgdorm.pyi"):
            unresolved += _record_stub_edge(sf, e.target_key, stub_to_rust, domains, counts)
        elif tf in domains:
            counts[(sf, tf, _edge_family(domains[sf], domains[tf]))] += 1
    out = tuple(
        ConstellationEdge(src=s, tgt=t, fam=f, weight=w) for (s, t, f), w in sorted(counts.items())
    )
    return out, unresolved


@cache
def _extract_cached(root: Path) -> ConstellationData:
    extraction = extract_repository(root, paths=collect_production_paths(root))
    sym_file = {s.symbol_key: s.file_path for s in extraction.symbols}
    sym_counts: Counter[str] = Counter(s.file_path for s in extraction.symbols)

    meta_by_path: dict[str, tuple[str, str, str]] = {}
    for f in extraction.files:
        info = classify_prod_file(f.file_path)
        if info is not None:
            meta_by_path[f.file_path] = info

    domains = {p: info[2] for p, info in meta_by_path.items()}
    stub_to_rust = _build_ffi_map(extraction.edges, sym_file)
    edges, unresolved = _resolve_edges(extraction.edges, sym_file, stub_to_rust, domains)

    files = tuple(
        ConstellationFile(
            path=p,
            comp=info[0],
            sub=info[1],
            domain=info[2],
            symbols=sym_counts[p],
        )
        for p, info in sorted(meta_by_path.items())
    )
    return ConstellationData(
        ffi_binds=len(stub_to_rust),
        unresolved_ffi=unresolved,
        files=files,
        edges=edges,
    )


def extract_constellation(root: Path = REPO_ROOT) -> ConstellationData:
    """Extract production constellation data offline from `root`."""
    return _extract_cached(root.resolve())
