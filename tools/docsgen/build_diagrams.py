"""Build-time generator and input-hash cache for `arch-*.svg` and `bench-*.svg` diagrams."""

import hashlib
import re
from pathlib import Path

from archmap.maps import DIAGRAMS
from archmap.svg import digest, graphviz_available, render, stamp, stamp_text
from docsgen.bench import chart_files
from docsgen.bench_footprint import chart_files as footprint_chart_files
from docsgen.bench_interactive import render_duration_svg_files
from docsgen.bench_load_docs import render_load_charts
from docsgen.paths import BUILD_DIAGRAMS_DIR, DIAGRAMS_DIR

_BENCH_STAMP_RE = re.compile(r"<!-- docsgen sha256=(?P<digest>[0-9a-f]{64}) -->")


def _bench_digest(svg: str) -> str:
    return hashlib.sha256(svg.encode("utf-8")).hexdigest()


def _bench_stamp(path: Path) -> str | None:
    if not path.is_file():
        return None
    m = _BENCH_STAMP_RE.search(path.read_text(encoding="utf-8")[:200])
    return m.group("digest") if m else None


def _generated_bench_map() -> dict[str, str]:
    merged = {
        **chart_files(),
        **render_duration_svg_files(),
        **render_load_charts(),
        **footprint_chart_files(),
    }
    return {path.name: svg for path, svg in sorted(merged.items(), key=lambda kv: kv[0].name)}


def _build_arch_diagrams(out_dir: Path) -> list[Path]:
    written: list[Path] = []
    for d in DIAGRAMS:
        target = out_dir / f"{d.stem}.svg"
        built = d.build()
        expected = stamp_text(built) if d.kind == "svg" else digest(built)
        if stamp(target) == expected:
            continue
        if d.kind != "svg" and not graphviz_available():
            raise RuntimeError(
                f"Cannot render build-time diagram {target.name}: Graphviz (`dot`/`tred`) missing"
            )
        rendered = built if d.kind == "svg" else render(built, title=d.title)
        target.write_text(rendered, encoding="utf-8")
        written.append(target)
    return written


def _build_bench_diagrams(out_dir: Path) -> list[Path]:
    written: list[Path] = []
    for name, svg in _generated_bench_map().items():
        target = out_dir / name
        expected = _bench_digest(svg)
        if _bench_stamp(target) == expected:
            continue
        body = f"<!-- docsgen sha256={expected} -->\n{svg}"
        target.write_text(body, encoding="utf-8")
        written.append(target)
    return written


def build_bench_diagrams(out_dir: Path = BUILD_DIAGRAMS_DIR) -> list[Path]:
    """Render stale or missing pure-Python `bench-*.svg` diagrams into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    return _build_bench_diagrams(out_dir)


def build_generated_diagrams(out_dir: Path = BUILD_DIAGRAMS_DIR) -> list[Path]:
    """Render stale or missing `arch-*.svg` and `bench-*.svg` diagrams into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    return [*_build_arch_diagrams(out_dir), *_build_bench_diagrams(out_dir)]


def generated_diagram_names() -> tuple[str, ...]:
    """Stable filenames of all build-time generated SVGs."""
    arch_names = [f"{d.stem}.svg" for d in DIAGRAMS]
    bench_names = sorted(_generated_bench_map())
    return tuple(sorted({*arch_names, *bench_names}))


def generated_diagram_paths(out_dir: Path = BUILD_DIAGRAMS_DIR) -> tuple[Path, ...]:
    """Expected filesystem paths of all build-time generated SVGs inside `out_dir`."""
    return tuple(out_dir / name for name in generated_diagram_names())


def resolve_diagram_path(
    filename: str,
    *,
    committed_dir: Path = DIAGRAMS_DIR,
    build_dir: Path = BUILD_DIAGRAMS_DIR,
) -> Path | None:
    """Resolve a diagram SVG from committed assets first, then the build-time cache."""
    for base in (committed_dir, build_dir):
        candidate = base / filename
        if candidate.is_file():
            return candidate
    return None
