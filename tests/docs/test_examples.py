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
import pgdorm.migrate._catalog as pgm_catalog
from docsgen import probes, wire
from pgdorm import typing as pgt
from pgdorm.testing import (
    PgContainerInfo,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    TestDB,
    normalize_sql_for_docs,
)

_PROBE_EXAMPLE_EXTRA_SOURCES: frozendict[str, tuple[str, ...]] = frozendict(
    {
        "sql_branch_coverage": (),
        "testing_your_app": (),
        "cookbook_probing_complex_and_migration_sql": ("pgdorm.migrate",),
    }
)
_SITE_PKG_PGDORM = "/site-packages/pgdorm/"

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


_DORM_SCHEMA_PATTERNS: tuple[str, ...] = ("dorm_(?:ro|rw)_[a-z0-9_]+",)


def _norm_docs_sql(sql: str) -> str:
    return normalize_sql_for_docs(sql, extra_schema_patterns=_DORM_SCHEMA_PATTERNS)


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
                        sql=_norm_docs_sql(st.sql),
                        rows=st.rows,
                        affected=st.rows_affected if not st.rows else 0,
                    )
                    for st in event.statements
                ),
            )
        )


_STANDALONE_EXAMPLES: frozenset[str] = frozenset({"try_pgdorm.py"})


def _discover_example_paths() -> list[Path]:
    return sorted(
        p
        for p in EXAMPLES_DIR.glob("*.py")
        if p.name != "schema.py"
        and p.name not in _STANDALONE_EXAMPLES
        and _EXAMPLE_FILE_RE.match(p.name) is not None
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
    cleaned = _norm_docs_sql(raw_stdout)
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


def _diagnosis_for_decision(
    q: SqlQueryCoverage,
    decision_indices: list[int],
) -> str:
    hit_outcomes = [q.branches[i].outcome for i in decision_indices if (q.hit_mask >> i) & 1]
    if not hit_outcomes:
        return "never evaluated"
    if len(hit_outcomes) == 1:
        return f"always {hit_outcomes[0]}"
    return ""


def _canonical_callsite_file(raw: str) -> str:
    posix = raw.replace("\\", "/")
    if _SITE_PKG_PGDORM in posix:
        _, tail = posix.rsplit(_SITE_PKG_PGDORM, 1)
        return f"python/pgdorm/{tail}"
    return posix


def _ordered_probe_queries(
    queries: tuple[SqlQueryCoverage, ...],
) -> list[tuple[SqlQueryCoverage, str]]:
    ranked: list[tuple[tuple[str, int, str, str, str], SqlQueryCoverage, str]] = []
    for q in queries:
        if q.callsites:
            cs = q.callsites[0]
            cfile = _canonical_callsite_file(cs.file)
            loc = f"{cfile}:{cs.line} ({cs.function})"
            label = f"{loc} [{q.op_tag}]" if q.op_tag else loc
            key = (cfile, cs.line, cs.function, q.op_tag or "", q.shape_hash)
        else:
            label = f"[{q.op_tag}] ({q.shape_hash[:8]})" if q.op_tag else q.shape_hash[:12]
            key = ("~", 0, "", q.op_tag or "", q.shape_hash)
        ranked.append((key, q, label))
    ranked.sort(key=lambda item: item[0])
    return [(q, label) for _, q, label in ranked]


def _build_probe_transcript(slug: str, report: SqlCoverageReport) -> str:
    probe_queries: list[probes.ProbeQuery] = []
    branchless = 0
    for q, label in _ordered_probe_queries(report.queries):
        if q.unprobeable_reason is None and q.total_count == 0:
            branchless += 1
        by_decision: dict[int, list[int]] = {}
        for idx, b in enumerate(q.branches):
            by_decision.setdefault(b.decision_id, []).append(idx)
        diag_by_decision = {
            did: _diagnosis_for_decision(q, idxs) for did, idxs in by_decision.items()
        }
        p_branches: list[probes.ProbeBranch] = []
        for idx, b in enumerate(q.branches):
            is_hit = bool((q.hit_mask >> idx) & 1)
            cnt = q.hit_counts[idx] if idx < len(q.hit_counts) else (1 if is_hit else 0)
            diag = "" if is_hit else diag_by_decision[b.decision_id]
            p_branches.append(
                probes.ProbeBranch(
                    index=idx + 1,
                    hit=is_hit,
                    hit_count=cnt,
                    kind=b.kind.value,
                    outcome=b.outcome,
                    sql_fragment=_norm_docs_sql(b.sql_fragment),
                    diagnosis=diag,
                )
            )
        probe_queries.append(
            probes.ProbeQuery(
                label=label,
                op_tag=q.op_tag,
                covered=q.covered_count,
                total=q.total_count,
                executions=q.executions,
                timing=q.probe_timing,
                app_sql=_norm_docs_sql(q.sql),
                branches=tuple(p_branches),
                probe_sql=_norm_docs_sql(q.probe_sql) if q.probe_sql is not None else None,
                unprobeable_reason=q.unprobeable_reason,
                unprobeable_ack_reason=q.unprobeable_ack_reason,
            )
        )
    return probes.format_probes(
        slug,
        probe_queries,
        branchless=branchless,
        unprobeable=len(report.unprobeable_queries),
        probe_errors=len(report.probe_error_queries),
    )


def _check_or_update_probe_snapshot(
    example_path: Path,
    slug_name: str,
    probe_recorder: SqlCoverageRecorder,
    *,
    update: bool,
) -> None:
    transcript = _build_probe_transcript(slug_name, probe_recorder.report())
    snapshot = probes.probes_path(slug_name)
    if update:
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text(transcript, encoding="utf-8")
        return
    recorded = snapshot.read_text(encoding="utf-8") if snapshot.is_file() else ""
    if transcript != recorded:
        diff = "\n".join(
            difflib.unified_diff(
                recorded.splitlines(),
                transcript.splitlines(),
                fromfile=f"examples/__probes__/{snapshot.name} (snapshot)",
                tofile=f"{example_path.name} (live probes)",
                lineterm="",
            )
        )
        raise AssertionError(
            f"Probe transcript drift in {example_path.name} "
            "(run `uv run --no-sync pytest tests/docs/test_examples.py --update-examples`):\n"
            f"{diff}"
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
    # Pre-initialize the shared `_pgdorm` ledger and clear the canonicalization cache outside the
    # wire trace so transcripts are 100% deterministic regardless of pytest-xdist worker order.
    pgm_catalog.clear_canon_cache()
    if slug_name in {
        "online_migrations",
        "cookbook_rolling_blue_green_deploy",
        "cookbook_probing_complex_and_migration_sql",
    } or slug_name.startswith("mig_"):
        await pgm.ensure_pgdorm_schema(pg_db)

    # Released examples prove behaviour (`# =>` output); their SQL may legitimately improve.
    canonical_wire = pg_info.major_version == 19 and not pg_info.pgbouncer and not COMPAT_EXAMPLES
    extra_sources = _PROBE_EXAMPLE_EXTRA_SOURCES.get(slug_name)
    probe_recorder = (
        SqlCoverageRecorder(
            sources=(str(example_path), *extra_sources),
            capture_probe_sql=True,
            root=REPO_ROOT,
            exact_counts=True,
        )
        if canonical_wire and extra_sources is not None
        else None
    )

    recorder = _WireRecorder()
    buf = io.StringIO()
    prev_dsn = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = pg_db.dsn or pg_info.dsn
    try:
        setup_fn = getattr(mod, "setup", None)
        ctx: Any = await setup_fn(pg_db) if callable(setup_fn) else None

        pg_db.set_telemetry(recorder)
        probe_cm = probe_recorder if probe_recorder is not None else contextlib.nullcontext()
        with probe_cm, contextlib.redirect_stdout(buf):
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

    if bool(request.config.getoption("--update-examples")):
        _rewrite_expected_lines(example_path, actual)
        if canonical_wire:
            _guard_round_trip_budget(example_path, snapshot, recorder.flushes)
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            snapshot.write_text(transcript, encoding="utf-8")
            if probe_recorder is not None:
                _check_or_update_probe_snapshot(
                    example_path, slug_name, probe_recorder, update=True
                )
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
        if probe_recorder is not None:
            _check_or_update_probe_snapshot(example_path, slug_name, probe_recorder, update=False)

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
def test_examples_loc_prefixes_imports_and_docs_directives(
    request: pytest.FixtureRequest,
) -> None:
    if request.config.getoption("--update-examples"):
        pytest.skip("hygiene runs after docsgen sync, not during --update-examples")
    tools = _load_module(EXAMPLES_DIR / "_tools.py", "_pgdorm_examples_tools")
    errors: list[str] = tools.check_all()
    assert not errors, "Examples hygiene check failed:\n  " + "\n  ".join(errors)
