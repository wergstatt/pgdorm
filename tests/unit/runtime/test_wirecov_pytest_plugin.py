"""Unit tests for the built-in wirecov pytest plugin and SQL callsite annotator."""

import argparse
import asyncio
import importlib
import json
import os
import struct
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageProxy,
    SqlCoverageReport,
    SqlQueryCoverage,
)

pytestmark = pytest.mark.unit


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
    ann = importlib.import_module("pgdorm.testing._wirecov_annotate")

    assert ann.parse_annotate_mode("off") == ()
    assert ann.parse_annotate_mode("false") == ()
    assert ann.parse_annotate_mode("auto") == ("sqlalchemy", "psycopg", "asyncpg", "django")
    assert ann.parse_annotate_mode("psycopg, sqlalchemy, psycopg") == ("psycopg", "sqlalchemy")
    with pytest.raises(ValueError, match="Unknown --wirecov-annotate driver"):
        ann.parse_annotate_mode("psycopg,bogus")

    # Empty/whitespace and already-annotated SQL pass through unchanged.
    assert ann.annotate_sql("") == ""
    assert ann.annotate_sql("   ") == "   "
    pre = "/* src:app.py:7 (fn) */ SELECT 1"
    assert ann.annotate_sql(pre) == pre

    # User SQL gets annotated with relative POSIX path + line + function and roundtrips cleanly.
    annotated = ann.annotate_sql("SELECT 1 FROM guest WHERE active = true", base_dir=Path.cwd())
    assert annotated.startswith("/* src:tests/unit/runtime/test_wirecov_pytest_plugin.py:")
    assert (
        "(test_parse_annotate_mode_and_annotate_sql_roundtrip) */ SELECT 1 FROM guest" in annotated
    )
    sites = SqlCoverageProxy.extract_comment_callsites(annotated, "SELECT 1")
    assert len(sites) == 1
    assert sites[0].file.endswith("test_wirecov_pytest_plugin.py")
    assert sites[0].function == "test_parse_annotate_mode_and_annotate_sql_roundtrip"

    # Relative path outside base_dir falls back to absolute POSIX path.
    outside = ann.annotate_sql("SELECT 2", base_dir=tmp_path)
    assert "test_wirecov_pytest_plugin.py" in outside

    # Synthetic code filenames (`<string>`) and site-packages paths are skipped cleanly.
    ns: dict[str, Any] = {"annotate_sql": ann.annotate_sql, "tmp_path": tmp_path}
    exec("res = annotate_sql('SELECT 3', base_dir=tmp_path)", ns)
    assert "test_wirecov_pytest_plugin.py" in ns["res"]

    fake_site_code = compile(
        "res = annotate_sql('SELECT 4', base_dir=tmp_path)",
        "/opt/venv/lib/python3.15/site-packages/thirdparty/mod.py",
        "exec",
    )
    exec(fake_site_code, ns)
    assert "site-packages" not in ns["res"]

    # Skipping all caller prefixes gracefully leaves SQL unannotated.
    unmatched = ann.annotate_sql(
        "SELECT 1", base_dir=tmp_path, skip_prefixes=(str(Path(__file__).parent),)
    )
    assert unmatched == "SELECT 1"


async def test_callsite_annotator_installs_and_restores_driver_hooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ann = importlib.import_module("pgdorm.testing._wirecov_annotate")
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

    class _FakeAsyncpgConn:
        async def fetch(self, query: object, *args: object) -> str:
            seen.append(query)
            return "fetched"

    class _FakeDjangoCursor:
        def execute(self, query: object, params: object = None) -> str:
            seen.append(query)
            return "dj-ok"

    fake_psycopg = ModuleType("psycopg")
    fake_psycopg.__dict__["Cursor"] = _FakeCursor
    fake_psycopg.__dict__["AsyncCursor"] = _FakeAsyncCursor
    fake_psycopg.__dict__["ClientCursor"] = int  # immutable built-in exercises TypeError guard
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    fake_asyncpg = ModuleType("asyncpg")
    fake_asyncpg.__dict__["Connection"] = _FakeAsyncpgConn
    monkeypatch.setitem(sys.modules, "asyncpg", fake_asyncpg)

    fake_django = ModuleType("django.db.backends.utils")
    fake_django.__dict__["CursorWrapper"] = _FakeDjangoCursor
    monkeypatch.setitem(sys.modules, "django.db.backends.utils", fake_django)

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

    # Read-only target setattr failure & non-callable attribute return None cleanly.
    assert ann._wrap_method_arg0(int, "bit_length", Path.cwd()) is None
    assert ann._wrap_method_arg0(_FakeEngine, "missing_attr", Path.cwd()) is None
    assert ann._load_optional_module("nonexistent_driver_pkg_xyz_123") is None
    assert ann._load_optional_module("json") is json

    annotator = ann.CallsiteAnnotator(
        ("unknown_driver", "psycopg", "sqlalchemy", "asyncpg", "django"),
        base_dir=Path.cwd(),
    )
    installed = annotator.install()
    assert installed == ("psycopg", "sqlalchemy", "asyncpg", "django")
    assert annotator.install() == installed  # idempotent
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
    await acur.execute(composable)
    assert seen[-1] is composable

    apg = _FakeAsyncpgConn()
    assert await apg.fetch("SELECT 100") == "fetched"
    assert isinstance(seen[-1], str)
    assert "/* src:" in seen[-1]

    dj = _FakeDjangoCursor()
    assert dj.execute("SELECT 101") == "dj-ok"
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

    # Missing or incomplete driver modules install zero hooks cleanly.
    empty_sa = ModuleType("sqlalchemy.engine")
    monkeypatch.setitem(sys.modules, "sqlalchemy.engine", empty_sa)
    monkeypatch.setitem(sys.modules, "psycopg", ModuleType("psycopg"))
    assert ann._install_sqlalchemy(Path.cwd()) == []
    assert ann._install_psycopg(Path.cwd()) == []
    monkeypatch.setitem(sys.modules, "sqlalchemy.engine", cast(Any, None))
    assert ann._install_sqlalchemy(Path.cwd()) == []
    monkeypatch.setitem(sys.modules, "psycopg", cast(Any, None))
    assert ann._install_psycopg(Path.cwd()) == []

    # Driver whose installer finds no hooks is skipped without failing.
    no_hook_ann = ann.CallsiteAnnotator(("psycopg",), base_dir=Path.cwd())
    assert no_hook_ann.install() == ()


def test_wirecov_plugin_validation_xdist_merge_and_baseline_diff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = importlib.import_module("_pgdorm_pytest")
    impl = importlib.import_module("pgdorm.testing._wirecov_pytest")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    # 1. Dormant when no --wirecov flags are passed.
    cfg_off = _make_config(plugin, [])
    plugin.pytest_configure(cfg_off)
    plugin.pytest_sessionfinish(cast(pytest.Session, _DummySession(cfg_off)))
    plugin.pytest_unconfigure(cfg_off)
    impl.testnodedown(object(), None)
    impl.testnodedown(type("_N", (), {"config": cfg_off})(), None)
    impl.sessionfinish(cast(pytest.Session, _DummySession(cfg_off)))
    impl.terminal_summary(cast(pytest.TerminalReporter, _DummyTerminalReporter()), cfg_off)
    impl.unconfigure(cfg_off)
    assert impl._parse_annotate("auto", enabled=False) == ()
    assert impl._parse_fail_under(80.0) == 80.0
    assert impl._evaluate_fail_under(_sample_report(hit_mask=0b11, hit_counts=(1, 1)), None) is None
    assert (
        impl._evaluate_fail_under(_sample_report(hit_mask=0b11, hit_counts=(1, 1)), 100.0) is None
    )
    assert impl._evaluate_fail_under(SqlCoverageReport(), 0.0) is None
    assert impl._evaluate_fail_under(SqlCoverageReport(), 50.0) is not None
    assert (
        impl._evaluate_fail_under(_sample_report(hit_mask=0b01, hit_counts=(1, 0)), 80.0)
        is not None
    )

    # resolve_wirecov_dsn & open_wirecov_proxy when plugin inactive.
    with pytest.raises(pytest.UsageError, match="wirecov_dsn requires"):
        impl.resolve_wirecov_dsn(cfg_off)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u@127.0.0.1:5432/db")
    assert impl.resolve_wirecov_dsn(cfg_off) == "postgresql://u@127.0.0.1:5432/db"
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with impl.open_wirecov_proxy(cfg_off, "postgresql://u@127.0.0.1:5432/db") as passthrough_dsn:
        assert passthrough_dsn == "postgresql://u@127.0.0.1:5432/db"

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
            "--pgdorm-wirecov",
            "--wirecov-annotate=off",
            f"--wirecov-base-dir={tmp_path}",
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

        class _NodeInvalid:
            def __init__(self) -> None:
                self.config = cfg
                self.gateway = type("_GW", (), {"id": "gw2"})()
                self.workeroutput = {"pgdorm_wirecov": {"schema_version": 999}}

        class _NodeEmpty:
            def __init__(self) -> None:
                self.config = cfg
                self.gateway = type("_GW", (), {"id": "gw3"})()
                self.workeroutput: dict[str, object] = {}

        plugin.pytest_testnodedown(_NodeOk(), None)
        plugin.pytest_testnodedown(_NodeBad(), None)
        plugin.pytest_testnodedown(_NodeInvalid(), "worker crashed")
        plugin.pytest_testnodedown(_NodeEmpty(), None)
        session = _DummySession(cfg)
        plugin.pytest_sessionfinish(cast(pytest.Session, session))
        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
        assert out_json.is_file()
        assert json.loads(out_json.read_text(encoding="utf-8"))["summary"]["covered_branches"] == 1

        tr = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(cast(pytest.TerminalReporter, tr), cfg)
        assert "pgdorm wirecov SQL branch coverage" in tr.sections
        assert "pgdorm wirecov SQL coverage diff" in tr.sections
        rendered = "\n".join(line for line, _ in tr.lines)
        assert "Incomplete xdist wirecov workers" in rendered
    finally:
        plugin.pytest_unconfigure(cfg)

    # 3b. Exercise fail_on_probe_error, fail_on_unprobeable, fail_on_regression, and show_term=False
    err_q = SqlQueryCoverage(
        shape_hash="err0000000000001",
        sql="SELECT 1",
        executions=1,
        probe_errors=("boom",),
    )
    unp_q = SqlQueryCoverage(
        shape_hash="unp0000000000001",
        sql="SELECT random()",
        executions=1,
        unprobeable_reason="volatile_function:random",
    )
    cfg_gates = _make_config(
        plugin,
        [
            "--wirecov",
            "--wirecov-annotate=off",
            "--wirecov-fail-on-probe-error",
            "--wirecov-fail-on-unprobeable",
            "--wirecov-fail-on-regression",
            f"--wirecov-baseline={baseline_path}",
            f"--wirecov-report=json:{tmp_path / 'quiet.json'}",
        ],
    )
    plugin.pytest_configure(cfg_gates)
    try:
        state = cfg_gates.stash[impl._STATE_KEY]
        opts = state.options
        assert impl._evaluate_failures(SqlCoverageReport(queries=(err_q,)), opts, ()) is not None
        assert impl._evaluate_failures(SqlCoverageReport(queries=(unp_q,)), opts, ()) is not None
        diff_reg = _sample_report(hit_mask=0b01, hit_counts=(1, 0)).diff(base_rep)
        assert (
            impl._evaluate_failures(
                _sample_report(hit_mask=0b01, hit_counts=(1, 0)),
                opts,
                (),
                diff=diff_reg,
            )
            is not None
        )
        # Non-OK exitstatus preserved; quiet report skips term section.
        session_int = _DummySession(cfg_gates, exitstatus=pytest.ExitCode.INTERRUPTED)
        plugin.pytest_sessionfinish(cast(pytest.Session, session_int))
        assert session_int.exitstatus == pytest.ExitCode.INTERRUPTED
        tr_quiet = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(cast(pytest.TerminalReporter, tr_quiet), cfg_gates)
        assert tr_quiet.sections == ["pgdorm wirecov SQL coverage diff"]
    finally:
        plugin.pytest_unconfigure(cfg_gates)

    # 4. Worker mode stores payload into config.workeroutput without writing report files.
    cfg_worker = _make_config(plugin, ["--wirecov", "--wirecov-annotate=off"])
    cfg_worker.__dict__["workerinput"] = {"workerid": "gw0"}
    cfg_worker.__dict__["workeroutput"] = {}
    plugin.pytest_configure(cfg_worker)
    try:
        plugin.pytest_sessionfinish(cast(pytest.Session, _DummySession(cfg_worker)))
        assert "pgdorm_wirecov" in cfg_worker.__dict__["workeroutput"]
        tr_w = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(cast(pytest.TerminalReporter, tr_w), cfg_worker)
        assert tr_w.sections == []
    finally:
        plugin.pytest_unconfigure(cfg_worker)

    # Worker without dict workeroutput is handled cleanly.
    cfg_worker_no_out = _make_config(plugin, ["--wirecov", "--wirecov-annotate=off"])
    cfg_worker_no_out.__dict__["workerinput"] = {"workerid": "gw1"}
    plugin.pytest_configure(cfg_worker_no_out)
    try:
        plugin.pytest_sessionfinish(cast(pytest.Session, _DummySession(cfg_worker_no_out)))
    finally:
        plugin.pytest_unconfigure(cfg_worker_no_out)


async def test_wirecov_plugin_proxy_lifecycle_env_restore_and_start_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = importlib.import_module("_pgdorm_pytest")
    impl = importlib.import_module("pgdorm.testing._wirecov_pytest")

    async def _minimal_pg(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                hdr = await reader.readexactly(8)
                length, code = struct.unpack("!ii", hdr)
                if code == 80_877_103:
                    writer.write(b"N")
                    await writer.drain()
                    continue
                if length > 8:
                    await reader.readexactly(length - 8)
                break
            writer.write(
                b"R"
                + struct.pack("!ii", 8, 0)
                + b"S"
                + struct.pack("!i", 4 + len(b"server_version\x0019.0\x00"))
                + b"server_version\x0019.0\x00"
                + b"Z"
                + struct.pack("!i", 5)
                + b"I"
            )
            await writer.drain()
            while True:
                tag_len = await reader.readexactly(5)
                tag = tag_len[:1]
                mlen = struct.unpack("!i", tag_len[1:])[0]
                if mlen > 4:
                    await reader.readexactly(mlen - 4)
                if tag == b"X":
                    break
                if tag == b"Q":
                    writer.write(
                        b"C"
                        + struct.pack("!i", 4 + len(b"SELECT 0\x00"))
                        + b"SELECT 0\x00"
                        + b"Z"
                        + struct.pack("!i", 5)
                        + b"I"
                    )
                    await writer.drain()
                elif tag == b"P":
                    writer.write(b"1" + struct.pack("!i", 4))
                elif tag == b"B":
                    writer.write(b"2" + struct.pack("!i", 4))
                elif tag == b"D":
                    writer.write(b"n" + struct.pack("!i", 4))
                elif tag == b"E":
                    writer.write(
                        b"C" + struct.pack("!i", 4 + len(b"SELECT 0\x00")) + b"SELECT 0\x00"
                    )
                elif tag == b"C":
                    writer.write(b"3" + struct.pack("!i", 4))
                elif tag == b"S":
                    writer.write(b"Z" + struct.pack("!i", 5) + b"I")
                    await writer.drain()
        except asyncio.IncompleteReadError, ConnectionResetError:
            pass
        finally:
            writer.close()

    # Invalid DSN fails during configure() and runs state.teardown().
    cfg_bad_dsn = _make_config(
        plugin, ["--wirecov", "--wirecov-annotate=off", "--wirecov-dsn=not-a-valid-dsn"]
    )
    with pytest.raises(RuntimeError):
        plugin.pytest_configure(cfg_bad_dsn)

    server = await asyncio.start_server(_minimal_pg, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    upstream_dsn = f"postgresql://postgres@127.0.0.1:{port}/db?sslmode=disable"
    monkeypatch.setenv("DATABASE_URL", "postgresql://original@localhost:5432/orig")
    monkeypatch.setenv("PGHOSTADDR", "127.0.0.1")
    monkeypatch.delenv("CUSTOM_DSN", raising=False)
    try:
        cfg = _make_config(
            plugin,
            [
                "--wirecov",
                "--wirecov-annotate=auto",
                f"--wirecov-dsn={upstream_dsn}",
                "--wirecov-dsn-env=DATABASE_URL",
                "--wirecov-dsn-env=CUSTOM_DSN",
            ],
        )

        def _exercise_sync() -> None:
            plugin.pytest_configure(cfg)
            try:
                active_dsn = impl.resolve_wirecov_dsn(cfg)
                assert active_dsn != upstream_dsn
                assert "127.0.0.1:" in active_dsn
                # Applying env again keeps original saved_env intact.
                state = cfg.stash[impl._STATE_KEY]
                assert state.session_proxy is not None
                state.apply_env(upstream_dsn, state.session_proxy)
                with impl.open_wirecov_proxy(cfg, upstream_dsn) as dyn_dsn:
                    assert dyn_dsn != upstream_dsn
                # Calling stop_proxy when loop is None still returns report.
                prev_loop = state.loop
                state.loop = None
                assert isinstance(state.stop_proxy(state.session_proxy), SqlCoverageReport)
                state.loop = prev_loop
                plugin.pytest_sessionfinish(cast(pytest.Session, _DummySession(cfg)))
                # Repeated teardown returns cached final_report cleanly.
                assert isinstance(state.teardown(), SqlCoverageReport)
                # Terminal summary without baseline diff (diff_report is None) & idempotent close.
                tr_ok = _DummyTerminalReporter()
                plugin.pytest_terminal_summary(cast(pytest.TerminalReporter, tr_ok), cfg)
                assert tr_ok.sections == ["pgdorm wirecov SQL branch coverage"]
                assert prev_loop is not None
                prev_loop.close()
            finally:
                plugin.pytest_unconfigure(cfg)

        await asyncio.to_thread(_exercise_sync)
        assert os.environ["DATABASE_URL"] == "postgresql://original@localhost:5432/orig"
        assert os.environ["PGHOSTADDR"] == "127.0.0.1"
        assert "CUSTOM_DSN" not in os.environ
    finally:
        server.close()
        await server.wait_closed()
