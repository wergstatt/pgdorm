"""Unit tests for the companion `pgdorm-wirecov` pytest plugin and SQL callsite annotator."""

import argparse
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm_wirecov._annotate import CallsiteAnnotator, annotate_sql, parse_annotate_mode
from pgdorm_wirecov._proxy import extract_comment_callsites


class _GroupStub:
    def __init__(self, ap: argparse.ArgumentParser) -> None:
        self._ap = ap

    def addoption(self, *opts: str, **kwargs: Any) -> None:
        self._ap.add_argument(*opts, **kwargs)


class _ParserStub:
    def __init__(self) -> None:
        self._ap = argparse.ArgumentParser(add_help=False)

    def getgroup(self, _name: str, _description: str = "") -> _GroupStub:
        return _GroupStub(self._ap)

    def parse(self, args: list[str]) -> argparse.Namespace:
        ns, _ = self._ap.parse_known_args(args)
        return ns


def _make_config(plugin: ModuleType, args: list[str]) -> pytest.Config:
    cfg = pytest.Config.fromdictargs({}, args)
    parser = _ParserStub()
    plugin.pytest_addoption(cast(pytest.Parser, parser))
    ns = parser.parse(args)
    for key, val in vars(ns).items():
        setattr(cfg.option, key, val)
    return cfg


def _sample_report(*, hit_mask: int, hit_counts: tuple[int, int]) -> SqlCoverageReport:
    b0 = SqlBranch(
        branch_id="b0",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="true",
        sql_fragment="active = $1",
        description="active true",
    )
    b1 = SqlBranch(
        branch_id="b1",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="false",
        sql_fragment="active = $1",
        description="active false",
    )
    q = SqlQueryCoverage(
        shape_hash="0123456789abcdef",
        sql="SELECT id FROM guest WHERE active = $1",
        callsites=(SqlCallsite(file="app/repo.py", line=19, function="fetch_active"),),
        branches=(b0, b1),
        hit_mask=hit_mask,
        hit_counts=hit_counts,
        executions=1,
    )
    return SqlCoverageReport(queries=(q,))


class _DummySession:
    def __init__(self, config: pytest.Config, exitstatus: int = pytest.ExitCode.OK) -> None:
        self.config = config
        self.exitstatus = exitstatus


class _DummyTerminalReporter:
    def __init__(self) -> None:
        self.sections: list[str] = []
        self.lines: list[tuple[str, dict[str, object]]] = []

    def section(self, title: str, sep: str = "=") -> None:
        self.sections.append(title)

    def write_line(self, line: str, **kwargs: object) -> None:
        self.lines.append((line, kwargs))


def test_parse_annotate_mode_and_annotate_sql_roundtrip(tmp_path: Path) -> None:
    assert parse_annotate_mode("off") == ()
    assert parse_annotate_mode("false") == ()
    assert parse_annotate_mode("auto") == ("sqlalchemy", "psycopg", "asyncpg", "django")
    assert parse_annotate_mode("psycopg, sqlalchemy, psycopg") == ("psycopg", "sqlalchemy")
    with pytest.raises(ValueError, match="Unknown --wirecov-annotate driver"):
        parse_annotate_mode("psycopg,bogus")

    # Empty/whitespace and already-annotated SQL pass through unchanged.
    assert annotate_sql("") == ""
    assert annotate_sql("   ") == "   "
    pre = "/* src:app.py:7 (fn) */ SELECT 1"
    assert annotate_sql(pre) == pre

    # User SQL gets annotated with relative POSIX path + line + function and roundtrips cleanly.
    annotated = annotate_sql("SELECT 1 FROM guest WHERE active = true", base_dir=Path.cwd())
    assert annotated.startswith("/* src:tests/unit/runtime/test_wirecov_pytest_plugin.py:")
    assert (
        "(test_parse_annotate_mode_and_annotate_sql_roundtrip) */ SELECT 1 FROM guest" in annotated
    )
    sites = extract_comment_callsites(annotated, "SELECT 1")
    assert len(sites) == 1
    assert sites[0].file.endswith("test_wirecov_pytest_plugin.py")
    assert sites[0].function == "test_parse_annotate_mode_and_annotate_sql_roundtrip"

    # Skipping all caller prefixes gracefully leaves SQL unannotated.
    unmatched = annotate_sql(
        "SELECT 1", base_dir=tmp_path, skip_prefixes=(str(Path(__file__).parent),)
    )
    assert unmatched == "SELECT 1"


async def test_callsite_annotator_installs_and_restores_driver_hooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []

    class _FakeCursor:
        def execute(self, query: object, params: object = None) -> str:
            seen.append(query)
            return "ok"

        def executemany(self, query: object, params: object = None) -> str:
            seen.append(query)
            return "ok"

    class _FakeAsyncCursor:
        async def execute(self, query: object, params: object = None) -> str:
            seen.append(query)
            return "async-ok"

    fake_psycopg = ModuleType("psycopg")
    fake_psycopg.__dict__["Cursor"] = _FakeCursor
    fake_psycopg.__dict__["AsyncCursor"] = _FakeAsyncCursor
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    listeners: list[object] = []

    class _FakeEngine:
        pass

    fake_sa_engine = ModuleType("sqlalchemy.engine")
    fake_sa_engine.__dict__["Engine"] = _FakeEngine
    fake_sa_event = ModuleType("sqlalchemy.event")
    fake_sa_event.__dict__["listen"] = lambda target, evt, fn, retval=False: listeners.append(
        (target, evt, fn, retval)
    )
    fake_sa_event.__dict__["remove"] = lambda _target, _evt, _fn: listeners.clear()
    monkeypatch.setitem(sys.modules, "sqlalchemy.engine", fake_sa_engine)
    monkeypatch.setitem(sys.modules, "sqlalchemy.event", fake_sa_event)

    annotator = CallsiteAnnotator(("psycopg", "sqlalchemy"), base_dir=Path.cwd())
    installed = annotator.install()
    assert installed == ("psycopg", "sqlalchemy")
    assert annotator.install() == ("psycopg", "sqlalchemy")  # idempotent
    assert len(listeners) == 1

    # Sync + async str queries are annotated; non-str composable objects pass through untouched.
    cur = _FakeCursor()
    assert cur.execute("SELECT 42") == "ok"
    assert isinstance(seen[-1], str)
    assert "/* src:" in seen[-1]
    composable = object()
    cur.execute(composable)
    assert seen[-1] is composable

    acur = _FakeAsyncCursor()
    assert await acur.execute("SELECT 99") == "async-ok"
    assert isinstance(seen[-1], str)
    assert "/* src:" in seen[-1]

    # SQLAlchemy listener returns annotated (statement, params).
    _, _, sa_fn, retval = cast(tuple[object, str, Any, bool], listeners[0])
    assert retval is True
    stmt_out, params_out = sa_fn(None, None, "SELECT 7", {"a": 1}, None, False)
    assert "/* src:" in stmt_out
    assert stmt_out.endswith("SELECT 7")
    assert params_out == {"a": 1}

    # Uninstall restores original methods and removes SQLAlchemy listener cleanly.
    annotator.uninstall()
    assert listeners == []
    seen.clear()
    cur.execute("SELECT 42")
    assert seen == ["SELECT 42"]


def test_wirecov_plugin_validation_xdist_merge_and_baseline_diff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = importlib.import_module("pgdorm_wirecov._pytest_plugin")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    # 1. Dormant when no --wirecov flags are passed.
    cfg_off = _make_config(plugin, [])
    plugin.pytest_configure(cfg_off)
    plugin.pytest_sessionfinish(cast(pytest.Session, _DummySession(cfg_off)))
    plugin.pytest_unconfigure(cfg_off)

    # 2. Validation errors fail fast via pytest.UsageError.
    with pytest.raises(pytest.UsageError, match="--wirecov-fail-under"):
        plugin.pytest_configure(_make_config(plugin, ["--wirecov-fail-under=105"]))
    with pytest.raises(pytest.UsageError, match="requires --wirecov-baseline"):
        plugin.pytest_configure(_make_config(plugin, ["--wirecov-fail-on-regression"]))
    with pytest.raises(pytest.UsageError, match="Failed to load --wirecov-baseline"):
        plugin.pytest_configure(
            _make_config(plugin, [f"--wirecov-baseline={tmp_path / 'nope.json'}"])
        )
    with pytest.raises(pytest.UsageError, match="Unknown --wirecov-annotate"):
        plugin.pytest_configure(_make_config(plugin, ["--wirecov", "--wirecov-annotate=bogus"]))
    with pytest.raises(pytest.UsageError, match="Invalid SQL coverage report spec"):
        plugin.pytest_configure(_make_config(plugin, ["--wirecov", "--wirecov-report=xml:bad"]))

    # 3. Worker payload roundtrip -> controller merge -> baseline diff + file exports + gates.
    baseline_path = tmp_path / "base.json"
    base_rep = _sample_report(hit_mask=0b11, hit_counts=(1, 1))
    baseline_path.write_text(base_rep.to_json(), encoding="utf-8")
    out_json = tmp_path / "out" / "wirecov.json"

    cfg = _make_config(
        plugin,
        [
            "--wirecov",
            "--wirecov-annotate=off",
            f"--wirecov-baseline={baseline_path}",
            "--wirecov-fail-on-regression",
            f"--wirecov-report=json:{out_json}",
            "--wirecov-report=term-missing",
        ],
    )
    plugin.pytest_configure(cfg)
    try:
        reg_rep = _sample_report(hit_mask=0b01, hit_counts=(1, 0))

        class _NodeOk:
            def __init__(self) -> None:
                self.config = cfg
                self.gateway = type("_GW", (), {"id": "gw0"})()
                self.workeroutput = {"pgdorm_wirecov": reg_rep.to_payload()}

        class _NodeBad:
            def __init__(self) -> None:
                self.config = cfg
                self.gateway = type("_GW", (), {"id": "gw1"})()
                self.workeroutput = {"pgdorm_wirecov": "not-a-mapping"}

        plugin.pytest_testnodedown(_NodeOk(), None)
        plugin.pytest_testnodedown(_NodeBad(), None)
        session = _DummySession(cfg)
        plugin.pytest_sessionfinish(cast(pytest.Session, session))
        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
        assert out_json.is_file()
        assert json.loads(out_json.read_text(encoding="utf-8"))["summary"]["covered_branches"] == 1

        tr = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(cast(pytest.TerminalReporter, tr), cfg)
        assert "pgdorm-wirecov SQL branch coverage" in tr.sections
        assert "pgdorm-wirecov SQL coverage diff" in tr.sections
        rendered = "\n".join(line for line, _ in tr.lines)
        assert "Incomplete xdist wirecov workers" in rendered
    finally:
        plugin.pytest_unconfigure(cfg)

    # 4. Worker mode stores payload into config.workeroutput without writing report files.
    cfg_worker = _make_config(plugin, ["--wirecov", "--wirecov-annotate=off"])
    cfg_worker.__dict__["workerinput"] = {"workerid": "gw0"}
    cfg_worker.__dict__["workeroutput"] = {}
    plugin.pytest_configure(cfg_worker)
    try:
        plugin.pytest_sessionfinish(cast(pytest.Session, _DummySession(cfg_worker)))
        assert "pgdorm_wirecov" in cfg_worker.__dict__["workeroutput"]
    finally:
        plugin.pytest_unconfigure(cfg_worker)
