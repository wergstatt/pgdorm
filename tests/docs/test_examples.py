import contextlib
import difflib
import importlib.util
import inspect
import io
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm.migrate as pgm
from docsgen import wire
from pgdorm import typing as pgt
from pgdorm.testing import PgContainerInfo, TestDB, normalize_sql_for_docs

REPO_ROOT = Path(__file__).resolve().parents[2]
# `tools/compat.py old-examples` points this at a released tag's examples: behaviour must hold.
COMPAT_EXAMPLES = os.environ.get("PGDORM_COMPAT_EXAMPLES_DIR")
COMPAT_WAIVED: frozenset[str] = frozenset(
    slug.strip()
    for slug in os.environ.get("PGDORM_COMPAT_WAIVED_EXAMPLES", "").split(",")
    if slug.strip()
)
EXAMPLES_DIR = Path(COMPAT_EXAMPLES) if COMPAT_EXAMPLES else REPO_ROOT / "examples"
if COMPAT_EXAMPLES:
    sys.path.insert(0, COMPAT_EXAMPLES)
    for _shared in ("schema", "_seed", "_tools"):
        sys.modules.pop(_shared, None)

# Accept both current `<slug>.py` and historical `<NNN>_<slug>.py` (from compat tags).
_EXAMPLE_FILE_RE = re.compile(r"^(?:\d{3}_)?([a-z][a-z0-9_]*)\.py$")
_EXPECT_LINE_RE = re.compile(r"^(\s*)# => (.*)$")
_EXPECT_EMPTY_RE = re.compile(r"^(\s*)# =>\s*$")
_UUIDV7_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_UTC_MIG_VER_RE = re.compile(r"\b\d{8}_[a-z]{6}(?=_|\b)")
_PG_MAJOR_RE = re.compile(r"\bmajor>=\d+")


class _WireRecorder:
    """Telemetry hook capturing every flush; independent of the examples' own `pool.trace()`."""

    __slots__ = ("flushes",)

    def __init__(self) -> None:
        self.flushes: list[wire.Flush] = []

    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        self.flushes.append(
            wire.Flush(
                rtts=event.sync_count,
                error=event.error_sqlstate,
                statements=tuple(
                    wire.Stmt(
                        sql=normalize_sql_for_docs(st.sql),
                        rows=st.rows,
                        affected=st.rows_affected if not st.rows else 0,
                    )
                    for st in event.statements
                ),
            )
        )


def _discover_example_paths() -> list[Path]:
    return sorted(
        p
        for p in EXAMPLES_DIR.glob("*.py")
        if p.name != "schema.py" and _EXAMPLE_FILE_RE.match(p.name) is not None
    )


def _load_module(path: Path, module_name: str) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not create module spec for {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _normalize_output(raw_stdout: str) -> list[str]:
    cleaned = normalize_sql_for_docs(raw_stdout)
    cleaned = _UUIDV7_RE.sub("<UUIDv7>", cleaned)
    cleaned = _UTC_MIG_VER_RE.sub("<UTC_VER>", cleaned)
    return cleaned.splitlines()


def _parse_expected_lines(path: Path) -> list[str]:
    expected: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if match := _EXPECT_LINE_RE.match(line):
            expected.append(match.group(2))
        elif _EXPECT_EMPTY_RE.match(line):
            expected.append("")
    return expected


def _rewrite_expected_lines(path: Path, actual: list[str]) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    expect_indices = [
        idx
        for idx, line in enumerate(lines)
        if _EXPECT_LINE_RE.match(line) or _EXPECT_EMPTY_RE.match(line)
    ]
    if len(expect_indices) != len(actual):
        raise AssertionError(
            f"{path.name}: --update-examples found {len(expect_indices)} `# =>` line(s) "
            f"but script printed {len(actual)} line(s); adjust `# =>` slots manually."
        )
    for idx, new_val in zip(expect_indices, actual, strict=True):
        indent = lines[idx][: len(lines[idx]) - len(lines[idx].lstrip())]
        lines[idx] = f"{indent}# => {new_val}" if new_val else f"{indent}# =>"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _guard_round_trip_budget(example_path: Path, snapshot: Path, flushes: list[wire.Flush]) -> None:
    """Ratchet: regenerating a transcript may lower its round trips, never silently raise them."""
    budget = (
        wire.recorded_round_trips(snapshot.read_text(encoding="utf-8"))
        if snapshot.is_file()
        else None
    )
    live = sum(fl.rtts for fl in flushes)
    if budget is not None and live > budget and not os.environ.get("PGDORM_ACCEPT_RTT_GROWTH"):
        raise AssertionError(
            f"{example_path.name}: round trips grew from {budget} to {live}. Find the extra "
            "flush, or re-run with PGDORM_ACCEPT_RTT_GROWTH=1 and justify the growth in review."
        )


def _discover_example_params() -> list[Any]:
    params: list[Any] = []
    for path in _discover_example_paths():
        match = _EXAMPLE_FILE_RE.match(path.name)
        normalized = f"{match.group(1)}.py" if match else path.name
        if normalized in COMPAT_WAIVED:
            params.append(
                pytest.param(
                    path,
                    id=path.name,
                    marks=pytest.mark.xfail(
                        strict=True,
                        reason="accepted compat break in tests/compat/accepted_breaks.toml",
                    ),
                )
            )
        else:
            params.append(pytest.param(path, id=path.name))
    return params


@pytest.mark.parametrize("example_path", _discover_example_params())
async def test_example_sqllogictest(
    example_path: Path,
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    mod = _load_module(example_path, f"_pgdorm_example_{example_path.stem}")
    run_fn = getattr(mod, "run", None)
    assert callable(run_fn), f"{example_path.name} must define `async def run(pool: pg.Pool)`"

    slug_match = _EXAMPLE_FILE_RE.match(example_path.name)
    assert slug_match is not None
    slug_name = slug_match.group(1)
    # Pre-initialize the shared `_pgdorm` ledger outside the wire trace so migration wire
    # transcripts are deterministic regardless of whether `tests/migrations/` ran earlier.
    if slug_name in {
        "online_migrations",
        "assimilating_legacy_hostel",
        "cookbook_rolling_blue_green_deploy",
    } or slug_name.startswith("mig_"):
        await pgm.ensure_pgdorm_schema(pg_db)

    recorder = _WireRecorder()
    buf = io.StringIO()
    prev_dsn = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = pg_db.dsn or pg_info.dsn
    try:
        setup_fn = getattr(mod, "setup", None)
        ctx: Any = await setup_fn(pg_db) if callable(setup_fn) else None

        pg_db.set_telemetry(recorder)
        with contextlib.redirect_stdout(buf):
            if ctx is not None or len(inspect.signature(run_fn).parameters) >= 2:
                await run_fn(pg_db, ctx)
            else:
                await run_fn(pg_db)
    finally:
        pg_db.set_telemetry(None)
        if prev_dsn is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_dsn

    actual = _normalize_output(buf.getvalue())
    expected = _parse_expected_lines(example_path)
    assert expected, f"{example_path.name} must declare at least one inline `# => ...` expectation"

    # Wire snapshots are canonical for PG 19 over a direct connection only: older servers
    # and PgBouncer's unnamed statements may legitimately differ in the SQL that goes out.
    transcript = wire.format_transcript(slug_name, recorder.flushes)
    snapshot = wire.wire_path(slug_name)
    # Released examples prove behaviour (`# =>` output); their SQL may legitimately improve.
    canonical_wire = pg_info.major_version == 19 and not pg_info.pgbouncer and not COMPAT_EXAMPLES

    if bool(request.config.getoption("--update-examples")):
        _rewrite_expected_lines(example_path, actual)
        if canonical_wire:
            _guard_round_trip_budget(example_path, snapshot, recorder.flushes)
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            snapshot.write_text(transcript, encoding="utf-8")
        return

    if canonical_wire:
        recorded = snapshot.read_text(encoding="utf-8") if snapshot.is_file() else ""
        if transcript != recorded:
            diff = "\n".join(
                difflib.unified_diff(
                    recorded.splitlines(),
                    transcript.splitlines(),
                    fromfile=f"examples/__wire__/{snapshot.name} (snapshot)",
                    tofile=f"{example_path.name} (live wire)",
                    lineterm="",
                )
            )
            raise AssertionError(
                f"Wire transcript drift in {example_path.name} "
                f"(run `uv run --no-sync pytest tests/test_examples.py --update-examples`):\n{diff}"
            )

    if COMPAT_EXAMPLES:
        expected = [_PG_MAJOR_RE.sub("major>=<PG>", line) for line in expected]
        actual = [_PG_MAJOR_RE.sub("major>=<PG>", line) for line in actual]

    if actual != expected:
        diff = "\n".join(
            difflib.unified_diff(
                expected,
                actual,
                fromfile=f"{example_path.name} (# => expected)",
                tofile=f"{example_path.name} (live PG output)",
                lineterm="",
            )
        )
        raise AssertionError(
            f"Example output drift in {example_path.name} "
            f"(run `uv run --no-sync pytest tests/test_examples.py --update-examples`):\n{diff}"
        )


@pytest.mark.skipif(bool(COMPAT_EXAMPLES), reason="hygiene applies to the working tree only")
def test_examples_loc_prefixes_imports_and_docs_directives() -> None:
    tools = _load_module(EXAMPLES_DIR / "_tools.py", "_pgdorm_examples_tools")
    errors: list[str] = tools.check_all()
    assert not errors, "Examples hygiene check failed:\n  " + "\n  ".join(errors)
