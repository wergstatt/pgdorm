"""Unit tests for zero-execution PG Describe and cross-release query compatibility manifests."""

import importlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate._catalog import MigrationError
from pgdorm.migrate._exec import (
    QueryCompatFailure,
    QueryCompatReport,
    load_query_manifest,
)
from pgdorm.runtime import (
    DescribedColumn,
    ParamDesc,
    PreparedContractIssue,
    PreparedVerifyReport,
    QueryDescription,
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
    SqlReportTargets,
)

_desc_mod = importlib.import_module("pgdorm.runtime._primitives._describe")
_desc_runner_mod = importlib.import_module("pgdorm.runtime._exec._describe_runner")
_tx_settings_mod = importlib.import_module("pgdorm.runtime._exec._tx_settings")

pytestmark = pytest.mark.unit


class _StubPgRes:
    def __init__(
        self,
        *,
        status: int,
        params: tuple[int, ...] = (),
        cols: tuple[tuple[bytes | None, int, int, int, int], ...] = (),
        err_fields: dict[int, bytes] | None = None,
        error_message: bytes = b"",
    ) -> None:
        self.status = status
        self._params = params
        self._cols = cols
        self._err = err_fields or {}
        self.error_message = error_message

    @property
    def nparams(self) -> int:
        return len(self._params)

    @property
    def nfields(self) -> int:
        return len(self._cols)

    def param_type(self, param_number: int, /) -> int:
        return self._params[param_number]

    def fname(self, column_number: int, /) -> bytes | None:
        return self._cols[column_number][0]

    def ftype(self, column_number: int, /) -> int:
        return self._cols[column_number][1]

    def ftable(self, column_number: int, /) -> int:
        return self._cols[column_number][2]

    def ftablecol(self, column_number: int, /) -> int:
        return self._cols[column_number][3]

    def fmod(self, column_number: int, /) -> int:
        return self._cols[column_number][4]

    def error_field(self, fieldcode: int, /) -> bytes | None:
        return self._err.get(fieldcode)


class _StubPgConn:
    def __init__(self, responses: list[_StubPgRes | None]) -> None:
        self.sent: list[tuple[str, object]] = []
        self._responses = list(responses)
        self._flush_calls = 0
        self._notifies = [object()]

    def enter_pipeline_mode(self) -> None:
        pass

    def exit_pipeline_mode(self) -> None:
        pass

    def send_prepare(
        self, name: bytes, command: bytes, param_types: Sequence[int] | None = None
    ) -> None:
        self.sent.append(("prepare", (name, command, param_types)))

    def send_describe_prepared(self, name: bytes) -> None:
        self.sent.append(("describe", name))

    def send_close_prepared(self, name: bytes) -> None:
        self.sent.append(("close", name))

    def pipeline_sync(self) -> None:
        self.sent.append(("sync", None))

    def consume_input(self) -> None:
        pass

    def is_busy(self) -> int:
        return 0 if (len(self.sent) >= 8 and self._responses) else 1

    def get_result(self) -> _StubPgRes | None:
        return self._responses.pop(0) if self._responses else None

    def notifies(self) -> object | None:
        return self._notifies.pop(0) if self._notifies else None

    def flush(self) -> int:
        self._flush_calls += 1
        return 1 if self._flush_calls == 1 else 0


def test_describe_dataclasses_pipeline_gen_and_group_parsing() -> None:
    desc_ok = QueryDescription(
        sql="SELECT id FROM t WHERE id = $1",
        shape_hash=42,
        params=(ParamDesc(position=1, oid=20, pg_type="int8"),),
        columns=(
            DescribedColumn(
                name="id", oid=20, table_oid=100, column_id=1, nullable=False, pg_type="int8"
            ),
        ),
    )
    assert desc_ok.columns[0].nullable is False

    rep_ok = PreparedVerifyReport(checked=2)
    assert rep_ok.ok is True
    assert "all OK" in rep_ok.format_text()
    rep_ok.assert_ok()

    rep_bad = PreparedVerifyReport(
        checked=2,
        issues=(
            PreparedContractIssue(
                label="fetch_guest",
                sql="SELECT bad FROM guest",
                sqlstate="42703",
                message='column "bad" does not exist',
                shape_hash=99,
            ),
        ),
    )
    assert rep_bad.ok is False
    assert "42703" in rep_bad.format_text()
    with pytest.raises(AssertionError, match="fetch_guest"):
        rep_bad.assert_ok()

    # Drive _describe_pipeline_gen with 1 ok statement and 1 error statement
    ok_prep = _StubPgRes(status=1)
    ok_desc = _StubPgRes(status=1, params=(20,), cols=((b"guest_id", 20, 500, 1, -1),))
    ok_close = _StubPgRes(status=1)
    sync = _StubPgRes(status=10)
    err_prep = _StubPgRes(
        status=7,
        err_fields={
            ord("C"): b"42702",
            ord("M"): b'column reference "created_at" is ambiguous',
            ord("P"): b"8",
        },
        error_message=b"ambiguous",
    )
    conn = _StubPgConn(
        [ok_prep, None, ok_desc, None, ok_close, None, sync, err_prep, None, sync, None]
    )
    gen = _desc_mod._describe_pipeline_gen(
        conn,
        [("SELECT guest_id FROM guest WHERE guest_id = $1", (20,)), ("SELECT created_at", ())],
        wait_rw=3,
        wait_r=1,
        ready_r=1,
        ready_w=2,
        sync_status=10,
    )
    wait_dir = next(gen)
    assert wait_dir == 3
    groups: object = None
    while True:
        try:
            wait_dir = gen.send(3)
        except StopIteration as stop:
            groups = stop.value
            break
    assert isinstance(groups, list)
    assert len(groups) == 2
    assert len(conn.sent) == 8

    o1 = _desc_mod.parse_describe_group(groups[0], fatal_status=7)
    assert o1.error is None
    assert o1.params == (20,)
    assert o1.columns == (("guest_id", 20, 500, 1, -1),)

    o2 = _desc_mod.parse_describe_group(groups[1], fatal_status=7)
    assert o2.error is not None
    assert o2.error.sqlstate == "42702"
    assert o2.error.position == 8
    assert "ambiguous" in o2.error.message


async def test_query_manifest_export_load_report_and_cli_sql_cov_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="abc123",
                sql="SELECT g.guest_id FROM desk.guest AS g WHERE g.guest_id = $1",
                op_tag="get_guest",
                callsites=(
                    SqlCallsite(file=Path("app/queries.py"), line=12, function="get_guest"),
                ),
                executions=3,
            ),
        )
    )
    manifest_json = report.to_manifest(base_dir=tmp_path)
    parsed = json.loads(manifest_json)
    assert parsed["format"] == "pgdorm-query-manifest"
    assert parsed["version"] == 1
    assert parsed["queries"][0]["shape_hash"] == "abc123"
    assert parsed["queries"][0]["op_tag"] == "get_guest"

    # SqlReportTargets supports manifest:<path>
    m_path = tmp_path / "out" / "queries.manifest.json"
    targets = SqlReportTargets.parse([f"manifest:{m_path}"])
    targets.write_files(report, base_dir=tmp_path)
    assert m_path.is_file()

    # load_query_manifest accepts manifest file, SqlCoverageReport JSON, in-memory report & mapping
    entries_file, path_str = load_query_manifest(m_path)
    assert path_str == str(m_path)
    assert len(entries_file) == 1
    assert entries_file[0].shape_hash == "abc123"

    cov_path = tmp_path / "sql-cov.json"
    cov_path.write_text(report.to_json(), encoding="utf-8")
    entries_cov, _ = load_query_manifest(cov_path)
    assert entries_cov[0].sql == entries_file[0].sql

    entries_rep, none_path = load_query_manifest(report)
    assert none_path is None
    assert entries_rep[0].op_tag == "get_guest"

    entries_map, _ = load_query_manifest(
        {
            "format": "pgdorm-query-manifest",
            "version": 1,
            "queries": [
                {
                    "shape_hash": "h1",
                    "sql": "SELECT 1",
                    "callsites": [{"file": "a.py", "line": 3}, {"file": "missing_line.py"}, 999],
                    "param_oids": [23],
                }
            ],
        }
    )
    assert entries_map[0].callsites == ("a.py:3",)
    assert entries_map[0].param_oids == (23,)

    # Validation errors on bad manifests
    with pytest.raises(MigrationError, match="Failed to read"):
        load_query_manifest(tmp_path / "missing.json")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(MigrationError, match="Invalid JSON"):
        load_query_manifest(bad_json)
    bad_root = tmp_path / "list.json"
    bad_root.write_text("[]", encoding="utf-8")
    with pytest.raises(MigrationError, match="JSON object"):
        load_query_manifest(bad_root)
    with pytest.raises(MigrationError, match="Unsupported query manifest format"):
        load_query_manifest({"format": "other", "queries": []})
    with pytest.raises(MigrationError, match="'queries' list"):
        load_query_manifest({})
    with pytest.raises(MigrationError, match="must be a JSON list"):
        load_query_manifest({"format": "pgdorm-query-manifest", "queries": "nope"})
    with pytest.raises(MigrationError, match="must be a JSON object"):
        load_query_manifest({"format": "pgdorm-query-manifest", "queries": [1]})
    with pytest.raises(MigrationError, match="non-empty 'sql'"):
        load_query_manifest({"format": "pgdorm-query-manifest", "queries": [{"shape_hash": "x"}]})
    with pytest.raises(MigrationError, match="non-empty 'shape_hash'"):
        load_query_manifest({"format": "pgdorm-query-manifest", "queries": [{"sql": "SELECT 1"}]})
    with pytest.raises(MigrationError, match="Invalid param_oids"):
        load_query_manifest(
            {
                "format": "pgdorm-query-manifest",
                "queries": [{"shape_hash": "x", "sql": "SELECT $1", "param_oids": ["bad"]}],
            }
        )

    # QueryCompatReport formatting & assertion
    ok_rep = QueryCompatReport(checked=1)
    assert ok_rep.ok is True
    assert "all compatible" in ok_rep.format_text()
    ok_rep.assert_compatible()
    assert ok_rep.to_dict()["ok"] is True

    bad_rep = QueryCompatReport(
        checked=1,
        failures=(
            QueryCompatFailure(
                shape_hash="abc123",
                sql="SELECT created_at FROM a JOIN b ON TRUE",
                sqlstate="42702",
                message='column reference "created_at" is ambiguous',
                op_tag="list_joined",
                callsites=("app/queries.py:42",),
            ),
        ),
    )
    assert bad_rep.ok is False
    assert "42702" in bad_rep.format_text()
    bad_dict = bad_rep.to_dict()
    assert bad_dict["ok"] is False
    failures_json = bad_dict["failures"]
    assert isinstance(failures_json, list)
    assert len(failures_json) == 1
    first_fail = failures_json[0]
    assert isinstance(first_fail, dict)
    assert first_fail["sqlstate"] == "42702"
    with pytest.raises(MigrationError, match="42702"):
        bad_rep.assert_compatible()

    # CLI `pgdorm sql-cov export` across formats
    out_manifest = tmp_path / "exported.json"
    rc = await pgdm.run_cli(
        [
            "sql-cov",
            "export",
            "--input",
            str(cov_path),
            "--format",
            "manifest",
            "--output",
            str(out_manifest),
        ]
    )
    assert rc == 0
    assert json.loads(out_manifest.read_text(encoding="utf-8"))["format"] == "pgdorm-query-manifest"
    capsys.readouterr()

    for fmt_name in ("manifest", "lcov", "cobertura", "codequality", "probes", "term"):
        rc = await pgdm.run_cli(
            ["sql-cov", "export", "--input", str(cov_path), "--format", fmt_name]
        )
        assert rc == 0
        capsys.readouterr()

    rc_bad = await pgdm.run_cli(["sql-cov", "export", "--input", str(cov_path), "--format", "xml"])
    assert rc_bad == 1
    assert "Unsupported sql-cov export format" in capsys.readouterr().err

    rc_missing = await pgdm.run_cli(["sql-cov", "export", "--input", str(tmp_path / "nope.json")])
    assert rc_missing == 1
    assert "Failed to read SQL coverage file" in capsys.readouterr().err

    bad_cov = tmp_path / "bad_cov.json"
    bad_cov.write_text("{not-json", encoding="utf-8")
    rc_invalid = await pgdm.run_cli(["sql-cov", "export", "--input", str(bad_cov)])
    assert rc_invalid == 1
    assert "Invalid SQL coverage report" in capsys.readouterr().err

    # `pgdorm sql-cov` with no subcommand displays help and exits 0
    rc_help = await pgdm.run_cli(["sql-cov"])
    assert rc_help == 0
    capsys.readouterr()

    # Empty manifest short-circuits verify_queries_against_pool without touching DB
    exec_mod = importlib.import_module("pgdorm.migrate._exec._verify_queries")
    empty_rep = await exec_mod.verify_queries_against_pool(
        None,  # ty: ignore[invalid-argument-type]
        {"format": "pgdorm-query-manifest", "queries": []},
    )
    assert empty_rep.ok is True
    assert empty_rep.checked == 0

    # Empty describe_wire_statements & _query_label branches & TransactionTimeoutError on COMMIT
    assert await _desc_mod.describe_wire_statements(None, []) == []  # ty: ignore[invalid-argument-type]
    q_plain = pgd.select_expr(pgd.lit(1))
    c_plain = pgd.compile(q_plain)
    assert _desc_runner_mod._query_label(1, q_plain, c_plain) == "query[1]"
    q_tagged = pgd.select_expr(pgd.lit(1)).tag("my_tag")
    assert _desc_runner_mod._query_label(1, q_tagged, pgd.compile(q_tagged)) == "my_tag"

    class _TimeoutCommitTx:
        _begun = True
        _aborted = False

        async def _exec_raw(self, _stmts: object) -> None:
            raise pgd.errors.TransactionTimeoutError("deadline exceeded on commit")

    tx_stub = _TimeoutCommitTx()
    with pytest.raises(pgd.errors.TransactionTimeoutError):
        await _tx_settings_mod._commit_tx_on_exit(tx_stub)  # ty: ignore[invalid-argument-type]
    assert tx_stub._aborted is True


async def test_pool_config_registry_and_verify_schema_unit_guards() -> None:
    dual_mod = importlib.import_module("pgdorm.runtime._pool._dual")
    read_pool_mod = importlib.import_module("pgdorm.runtime._pool._read_pool")
    from tests.test_support.dorm import Region, StageGuestFeed

    reg_a = pgd.Registry(Region)
    reg_b = pgd.Registry(Region)
    frozen_a = reg_a.freeze()

    cfg_a = pgd.PoolConfig(registry=reg_a)
    assert cfg_a.registry is reg_a
    assert cfg_a.verify_schema_on_connect is False
    cfg_frozen = pgd.PoolConfig(registry=frozen_a, verify_schema_on_connect=True)
    assert cfg_frozen.registry is frozen_a
    assert cfg_frozen.verify_schema_on_connect is True

    with pytest.raises(TypeError, match="Registry or FrozenRegistry"):
        pgd.PoolConfig(registry="not-a-registry")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="verify_schema_on_connect must be a bool"):
        pgd.PoolConfig(verify_schema_on_connect="yes")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="requires PoolConfig"):
        pgd.PoolConfig(verify_schema_on_connect=True)

    # DualPool registry resolution
    assert dual_mod._resolve_dual_registry(None, None) is None
    assert dual_mod._resolve_dual_registry(cfg_a, None) is reg_a
    assert dual_mod._resolve_dual_registry(None, cfg_a) is reg_a
    assert dual_mod._resolve_dual_registry(cfg_a, pgd.PoolConfig(registry=reg_a)) is reg_a
    with pytest.raises(ValueError, match="must match when both set"):
        dual_mod._resolve_dual_registry(cfg_a, pgd.PoolConfig(registry=reg_b))

    # _PoolDdlMixin._resolve_ddl_targets falls back to bound registry when targets omitted
    class _DdlHost(read_pool_mod._PoolDdlMixin):
        __slots__ = ("_registry",)

        def __init__(self, reg: pgd.Registry | None) -> None:
            self._registry = reg

    host_none = _DdlHost(None)
    assert host_none._resolve_ddl_targets(()) == ()
    assert host_none._resolve_ddl_targets((Region,)) == (Region,)
    host_reg = _DdlHost(reg_a)
    assert host_reg._resolve_ddl_targets(()) == (reg_a,)
    assert host_reg._resolve_ddl_targets((Region,)) == (Region,)

    # run_verify_schema_on_pool validation and temp-only short-circuit
    eng_stub: Any = None
    with pytest.raises(ValueError, match=r"verify_schema\(\) requires"):
        await _desc_runner_mod.run_verify_schema_on_pool(eng_stub, None, search_path=None)
    with pytest.raises(TypeError, match=r"verify_schema\(\) expects"):
        await _desc_runner_mod.run_verify_schema_on_pool(
            eng_stub,
            "bad",  # ty: ignore[invalid-argument-type]
            search_path=None,
        )
    temp_only_rep = await _desc_runner_mod.run_verify_schema_on_pool(
        eng_stub, pgd.Registry(StageGuestFeed), search_path=None
    )
    assert temp_only_rep.ok is True
    assert temp_only_rep.checked == 0
