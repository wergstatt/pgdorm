"""Shared plugin-session and internal-module helpers for `tests/unit/testing/*sql_cov*`."""

import importlib
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from typing import Any, Protocol, cast

import pytest

from pgdorm.query import Executable
from pgdorm.testing import SqlCallsite, SqlCoverageRecorder
from tests.unit.testing._plugin_helpers import (
    _DummySession,
    _DummyTerminalReporter,
    _DummyWorkerNode,
    _load_plugin_module,
    _make_config,
)


class CovStateProto(Protocol):
    active: int
    session: SqlCoverageRecorder | None


class PendingProbeProto(Protocol):
    @property
    def probe(self) -> Any: ...
    @property
    def targets(self) -> tuple[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]], ...]: ...


class SqlCovInternalProto(Protocol):
    _STATE: CovStateProto
    _SCOPED_RECORDERS: ContextVar[tuple[SqlCoverageRecorder, ...]]
    CoverageSchemaSpec: Any

    def prepare_query_probe(
        self, stmt: Executable[object] | None, compiled: Any
    ) -> tuple[Any, PendingProbeProto | None]: ...


class _SqlCovFacade:
    def __init__(self) -> None:
        rec = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
        cov = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
        runner = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")
        self._STATE = cov._STATE
        self._SCOPED_RECORDERS = cov._SCOPED_RECORDERS
        self.CoverageSchemaSpec = rec.CoverageSchemaSpec
        self.prepare_query_probe = runner.prepare_query_probe


def load_sql_cov_internal() -> SqlCovInternalProto:
    return cast(SqlCovInternalProto, _SqlCovFacade())


def load_plugin(config: pytest.Config | None = None) -> Any:
    return _load_plugin_module(cast(pytest.Config, config))


def run_plugin_session(
    plugin: Any,
    args: Sequence[str],
    workers: Sequence[tuple[str, Mapping[str, object], object]] = (),
    *,
    exitstatus: pytest.ExitCode = pytest.ExitCode.OK,
) -> tuple[pytest.ExitCode, _DummyTerminalReporter]:
    cfg = _make_config(plugin, list(args))
    prior = load_sql_cov_internal()._STATE.session
    plugin.pytest_configure(cfg)
    try:
        for wid, output, err in workers:
            plugin.pytest_testnodedown(
                _DummyWorkerNode(cfg, workeroutput=dict(output), worker_id=wid), err
            )
        session = _DummySession(cfg, exitstatus=exitstatus)
        plugin.pytest_sessionfinish(session)
        reporter = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(reporter, cfg)
        return pytest.ExitCode(session.exitstatus), reporter
    finally:
        plugin.pytest_unconfigure(cfg)
        if prior is not None:
            prior.install_session()
