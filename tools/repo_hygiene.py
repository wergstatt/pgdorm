import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

REPO_ROOT = Path(__file__).resolve().parent.parent

# Strict allowlist matching the exact file types used by pgdorm.
# Any new file extension must be added deliberately rather than slipping in accidentally.
ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".ambr",
        ".css",
        ".html",
        ".js",
        ".json",
        ".lock",
        ".md",
        ".png",
        ".py",
        ".pyi",
        ".rs",
        ".snap",
        ".sql",
        ".svg",
        ".toml",
        ".txt",
        ".woff2",
        ".yaml",
        ".yml",
    }
)

# Binary extensions explicitly permitted only under narrow asset paths.
ALLOWED_BINARY_PREFIXES: dict[str, tuple[str, ...]] = {
    ".png": ("docs/assets/art/brand/social-card.png",),
    ".woff2": ("docs/assets/fonts/",),
}

ALLOWED_EXACT_NAMES: frozenset[str] = frozenset(
    {
        ".coveragerc.unit",
        ".gitignore",
        ".python-version",
        "CODEOWNERS",
        "LICENSE",
        "allowed_signers",
        "py.typed",
    }
)

MAX_FILE_BYTES = 512 * 1024  # 512 KiB (largest today: uv.lock ~262 KiB)
MAX_SVG_BYTES = 192 * 1024  # 192 KiB: the full-Dormitory ERDs grow with the story (~135 KiB)
MAX_TOTAL_BYTES = 16 * 1024 * 1024  # 16 MiB working-tree budget (today: ~14.4 MiB)
MAX_CODE_FILE_LINES = 800
MAX_SOURCE_FILE_LINES = 450
MAX_CODE_FILE_BYTES = 46_080  # 45 KiB hard ceiling for `.py` and `.rs` source/test files
CODE_FILE_SUFFIXES: frozenset[str] = frozenset({".py", ".rs"})
SOURCE_CODE_PREFIXES: tuple[str, ...] = ("python/", "crates/")
CODE_SIZE_EXEMPT_EXACT: frozenset[str] = frozenset({"python/pgdorm/_pgdorm.pyi"})
CODE_SIZE_EXEMPT_PREFIXES: tuple[str, ...] = ("examples/",)

# Shrinking grandfather caps for pre-existing source/Rust-test files above MAX_SOURCE_FILE_LINES.
# New files under `python/` or `crates/` must stay <= 450 LOC; grandfathered files must not grow.
GRANDFATHERED_SOURCE_FILE_LINES: frozendict[str, int] = frozendict(
    {
        "crates/pgdorm-compiler/src/coverage/probe_dml/insert.rs": 476,
        "crates/pgdorm-compiler/src/coverage/probe_select/set_ops_with.rs": 469,
        "crates/pgdorm-compiler/src/ddl.rs": 467,
        "crates/pgdorm-compiler/src/emit/dml.rs": 530,
        "crates/pgdorm-compiler/src/emit/insert.rs": 518,
        "crates/pgdorm-compiler/src/visit/map.rs": 453,
        "crates/pgdorm-compiler/tests/compiler_invariants.rs": 493,
        "crates/pgdorm-compiler/tests/dml_merge_golden/merge.rs": 471,
        "crates/pgdorm-compiler/tests/select_golden.rs": 573,
        "crates/pgdorm-compiler/tests/sql_coverage_golden/cte_shadowing_and_nullability.rs": 491,
        "crates/pgdorm-compiler/tests/sql_coverage_golden/dml_nulls_not_distinct_and_batch.rs": 452,
        "crates/pgdorm-compiler/tests/sql_coverage_golden/stages_six_stage_and_limits.rs": 472,
        "crates/pgdorm-erd/src/graph.rs": 484,
        "crates/pgdorm-erd/src/layout.rs": 525,
        "crates/pgdorm-erd/src/tests.rs": 527,
        "crates/pgdorm-ir/src/schema/mod.rs": 495,
        "crates/pgdorm-py/src/ddl/mod.rs": 507,
        "crates/pgdorm-py/src/pool/mod.rs": 536,
        "crates/pgdorm-py/src/query/mod.rs": 502,
        "crates/pgdorm-wire/src/codec/mod.rs": 515,
        "crates/pgdorm-wire/src/stream.rs": 506,
        "crates/pgdorm-wire/tests/codec_roundtrip.rs": 487,
        "crates/pgdorm-wire/tests/protocol_faults/pooler_and_fusion.rs": 521,
        "python/pgdorm/codegraph/_extract/_py_orm_enrich.py": 522,
        "python/pgdorm/codegraph/_query/_inspect.py": 480,
        "python/pgdorm/codegraph/_sync/_telemetry.py": 459,
    }
)


def is_allowed_path(path: Path) -> bool:
    if path.name in ALLOWED_EXACT_NAMES:
        return True
    ext = path.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        return False
    prefixes = ALLOWED_BINARY_PREFIXES.get(ext)
    if prefixes is not None:
        return path.as_posix().startswith(prefixes)
    return True


def check_svg_content(path: Path, data: bytes) -> list[str]:
    errors: list[str] = []
    if len(data) > MAX_SVG_BYTES:
        errors.append(
            f"{path}: SVG exceeds {MAX_SVG_BYTES // 1024} KiB budget ({len(data) / 1024:.1f} KiB)."
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"{path}: SVG is not valid UTF-8 ({exc})."]

    lowered = text.lower()
    if "<image" in lowered or "data:image" in lowered:
        errors.append(
            f"{path}: SVG embeds a raster <image>/data:image blob; keep SVGs pure vector."
        )
    if "<script" in lowered:
        errors.append(f"{path}: SVG contains a <script> tag (disallowed for docs/Pages safety).")
    if (
        path.as_posix().startswith(("docs/assets/art/diagrams/", "docs/assets/erd/"))
        and "prefers-color-scheme: dark" not in lowered
    ):
        errors.append(
            f"{path}: diagram/ERD SVG must declare `@media (prefers-color-scheme: dark)`."
        )

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        errors.append(f"{path}: malformed SVG XML ({exc}).")
    else:
        if not root.tag.endswith("svg"):
            errors.append(f"{path}: root element is {root.tag!r}, expected <svg>.")
    return errors


def check_code_file_size(path: Path, data: bytes) -> list[str]:
    if path.suffix.lower() not in CODE_FILE_SUFFIXES:
        return []
    posix = path.as_posix()
    if posix in CODE_SIZE_EXEMPT_EXACT or posix.startswith(CODE_SIZE_EXEMPT_PREFIXES):
        return []
    errors: list[str] = []
    line_count = len(data.splitlines())
    if line_count > MAX_CODE_FILE_LINES:
        errors.append(
            f"{path}: exceeds {MAX_CODE_FILE_LINES}-line code file ceiling ({line_count} lines)."
        )
    elif posix.startswith(SOURCE_CODE_PREFIXES):
        source_cap = GRANDFATHERED_SOURCE_FILE_LINES.get(posix, MAX_SOURCE_FILE_LINES)
        if line_count > source_cap:
            if posix in GRANDFATHERED_SOURCE_FILE_LINES:
                errors.append(
                    f"{path}: grandfathered source file grew past its {source_cap}-line cap "
                    f"({line_count} lines; shrink toward <= {MAX_SOURCE_FILE_LINES} lines)."
                )
            else:
                errors.append(
                    f"{path}: exceeds {MAX_SOURCE_FILE_LINES}-line source file ceiling "
                    f"({line_count} lines; split module before merging)."
                )
    if len(data) > MAX_CODE_FILE_BYTES:
        errors.append(
            f"{path}: exceeds {MAX_CODE_FILE_BYTES:,}-byte code file ceiling ({len(data):,} bytes)."
        )
    return errors


def check_files(paths: Sequence[Path], *, root: Path = REPO_ROOT) -> list[str]:
    errors: list[str] = []
    total_bytes = 0

    for rel in paths:
        full = root / rel
        if not full.is_file():
            continue

        if not is_allowed_path(rel):
            errors.append(
                f"{rel}: disallowed file type "
                f"(allowed extensions: {sorted(ALLOWED_EXTENSIONS)}; "
                f"exact names: {sorted(ALLOWED_EXACT_NAMES)})."
            )
            continue

        data = full.read_bytes()
        size = len(data)
        total_bytes += size

        if rel.suffix.lower() not in ALLOWED_BINARY_PREFIXES and b"\x00" in data:
            errors.append(f"{rel}: contains NUL bytes (binary files must not be committed).")
            continue

        if size > MAX_FILE_BYTES:
            errors.append(
                f"{rel}: exceeds {MAX_FILE_BYTES // 1024} KiB single-file cap "
                f"({size / 1024:.1f} KiB)."
            )

        errors.extend(check_code_file_size(rel, data))

        if rel.suffix.lower() == ".svg":
            errors.extend(check_svg_content(rel, data))

    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(
            f"Repository working tree exceeds {MAX_TOTAL_BYTES // (1024 * 1024)} MiB budget "
            f"({total_bytes / (1024 * 1024):.2f} MiB)."
        )

    return errors


def list_tracked_and_staged_files(root: Path = REPO_ROOT) -> list[Path]:
    # Include both git-tracked files and untracked-but-not-ignored files so
    # Jujutsu (which snapshots working copy files automatically) catches new files immediately.
    res = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    return [Path(p.decode("utf-8")) for p in res.stdout.split(b"\x00") if p]


_APP = App(
    name="repo_hygiene.py",
    help="Enforce file-type allowlist, size caps, and SVG hygiene on pgdorm.",
)


@_APP.default
def _run_cli(
    *paths: Annotated[
        str,
        Parameter(
            help=(
                "Optional relative file paths to check (defaults to all tracked/non-ignored files)."
            )
        ),
    ],
) -> int:
    targets = [Path(p) for p in paths] if paths else list_tracked_and_staged_files()
    errors = check_files(targets)
    if errors:
        print(f"Repo hygiene failed ({len(errors)} issue(s)):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    total_kb = (
        sum((REPO_ROOT / p).stat().st_size for p in targets if (REPO_ROOT / p).is_file()) / 1024
    )
    print(f"OK: {len(targets)} file(s) passed repo hygiene ({total_kb:.1f} KiB total).")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
