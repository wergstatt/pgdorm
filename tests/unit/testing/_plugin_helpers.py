"""Shared stubs and helpers for SQL coverage pytest plugin unit tests."""

import importlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol, cast

import pytest

from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
)


class _FixtureProto(Protocol):
    def __wrapped__(self) -> Iterator[SqlCoverageRecorder]: ...


class _PluginProto(Protocol):
    sql_cov: _FixtureProto

    def pytest_addoption(self, parser: pytest.Parser) -> None: ...
    def pytest_configure(self, config: pytest.Config) -> None: ...
    def pytest_testnodedown(self, node: object, error: object) -> None: ...
    def pytest_sessionfinish(self, session: object) -> None: ...
    def pytest_terminal_summary(self, terminalreporter: object, config: pytest.Config) -> None: ...
    def pytest_unconfigure(self, config: pytest.Config) -> None: ...


def _load_plugin_module(_config: pytest.Config) -> _PluginProto:
    return cast(_PluginProto, importlib.import_module("pgdorm.testing._pytest_plugin"))


class _OptionGroupStub:
    def __init__(self, parser: _ParserStub) -> None:
        self._parser = parser

    def addoption(self, *opts: str, **kwargs: Any) -> None:
        self._parser.addoption(*opts, **kwargs)


class _ParserStub:
    def __init__(self) -> None:
        self._ap = __import__("argparse").ArgumentParser(add_help=False)

    def getgroup(self, _name: str, _description: str = "") -> _OptionGroupStub:
        return _OptionGroupStub(self)

    def addoption(self, *opts: str, **kwargs: Any) -> None:
        self._ap.add_argument(*opts, **kwargs)

    def parse(self, args: list[str]) -> object:
        ns, _ = self._ap.parse_known_args(args)
        return ns


def _make_config(plugin: _PluginProto, args: list[str]) -> pytest.Config:
    cfg = pytest.Config.fromdictargs({}, args)
    parser = _ParserStub()
    plugin.pytest_addoption(cast(pytest.Parser, parser))
    ns = parser.parse(args)
    for key, val in vars(ns).items():
        setattr(cfg.option, key, val)
    return cfg


def _sample_report(*, hit_mask: int, hit_counts: tuple[int, int]) -> SqlCoverageReport:
    branches = (
        SqlBranch(
            branch_id="b0",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="true",
            sql_fragment="active = $1",
            description="WHERE predicate true",
        ),
        SqlBranch(
            branch_id="b1",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="false",
            sql_fragment="active = $1",
            description="WHERE predicate false",
        ),
    )
    query = SqlQueryCoverage(
        shape_hash="0123456789abcdef",
        sql="SELECT id FROM guest WHERE active = $1",
        op_tag="desk.active_guests",
        callsites=(SqlCallsite(file=Path("app/queries.py"), line=12, function="load_active"),),
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=hit_counts,
        executions=1,
    )
    return SqlCoverageReport(queries=(query,))


class _DummySession:
    def __init__(self, config: pytest.Config, exitstatus: int = pytest.ExitCode.OK) -> None:
        self.config = config
        self.exitstatus = exitstatus


class _DummyTerminalReporter:
    def __init__(self) -> None:
        self.sections: list[str] = []
        self.lines: list[tuple[str, dict[str, object]]] = []

    def section(self, title: str, sep: str = "=") -> None:
        self.sections.append(f"{sep}:{title}")

    def write_line(self, line: str, **markup: object) -> None:
        self.lines.append((line, markup))


class _DummyGateway:
    def __init__(self, worker_id: str) -> None:
        self.id = worker_id


class _DummyWorkerNode:
    def __init__(
        self,
        config: object,
        *,
        workeroutput: object = None,
        worker_id: str = "gw0",
    ) -> None:
        self.config = config
        self.workeroutput = workeroutput
        self.gateway = _DummyGateway(worker_id)


def _set_xdist_attr(cfg: pytest.Config, attr: str, value: object) -> None:
    setattr(cfg, attr, value)


def _subprocess_env_without_cov(*, coverage_file: Path | None = None) -> dict[str, str]:
    """Return an env dict stripped of parent coverage.py / pytest-cov variables."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_", "COVERAGE_"))}
    if coverage_file is not None:
        env["COVERAGE_FILE"] = str(coverage_file)
    return env
