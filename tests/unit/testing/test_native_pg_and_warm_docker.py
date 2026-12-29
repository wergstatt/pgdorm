"""Hermetic unit tests for `_native_pg`, `_warm_docker`, `_containers`, and `_providers`."""

import ctypes
import importlib
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self, cast

import pytest

_native = importlib.import_module("pgdorm.testing._native_pg")
_warm = importlib.import_module("pgdorm.testing._containers")
_ctr = importlib.import_module("pgdorm.testing._containers")
_prov = importlib.import_module("pgdorm.testing._providers")

pytestmark = pytest.mark.unit


def _write_exec_shim(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_fake_pg_bin_dir(
    root: Path,
    *,
    major: int = 19,
    include_psql: bool = True,
    postgres_behavior: str = "ready",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _write_exec_shim(
        root / "initdb",
        "import pathlib, sys\n"
        "d = pathlib.Path(sys.argv[sys.argv.index('-D') + 1])\n"
        "d.mkdir(parents=True, exist_ok=True)\n"
        "(d / 'postgresql.conf').write_text('# conf\\n', encoding='utf-8')\n"
        "(d / 'pg_hba.conf').write_text('# hba\\n', encoding='utf-8')\n",
    )
    _write_exec_shim(
        root / "pg_ctl",
        "import pathlib, sys\n"
        "d = pathlib.Path(sys.argv[sys.argv.index('-D') + 1])\n"
        "print('pg_ctl stop noise', flush=True)\n"
        "(d / '.stopped').write_text('ok', encoding='utf-8')\n"
        f"with open({str(root / '.pg_ctl_calls')!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(str(d) + '\\n')\n",
    )
    if postgres_behavior == "ready":
        pg_body = (
            "import os, pathlib, sys, time\n"
            "if '--version' in sys.argv:\n"
            f"    print('postgres (PostgreSQL) {major}.0 (Fake)')\n"
            "    sys.exit(0)\n"
            "d = pathlib.Path(sys.argv[sys.argv.index('-D') + 1])\n"
            "(d / '.new_session').write_text(str(os.getpgid(0) == os.getpid()), encoding='utf-8')\n"
            "print('database system is ready to accept connections', flush=True)\n"
            "deadline = time.monotonic() + 5.0\n"
            "while not (d / '.stopped').exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.01)\n"
        )
    elif postgres_behavior == "exit_early":
        pg_body = (
            "import sys\n"
            "if '--version' in sys.argv:\n"
            f"    print('postgres (PostgreSQL) {major}.0 (Fake)')\n"
            "    sys.exit(0)\n"
            "print('fatal startup error', file=sys.stderr, flush=True)\n"
            "sys.exit(2)\n"
        )
    else:
        pg_body = (
            "import sys\n"
            "if '--version' in sys.argv:\n"
            "    print('garbage version')\n"
            "    sys.exit(0)\n"
        )
    _write_exec_shim(root / "postgres", pg_body)
    if include_psql:
        _write_exec_shim(root / "psql", "import sys\nsys.exit(0)\n")
    return root


def test_find_native_pg_binaries_and_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    bad_ver_dir = _make_fake_pg_bin_dir(tmp_path / "bad_ver", postgres_behavior="bad_ver")
    pg18_dir = _make_fake_pg_bin_dir(tmp_path / "pg18", major=18)
    pg19_no_psql = _make_fake_pg_bin_dir(tmp_path / "pg19_no_psql", major=19, include_psql=False)
    pg19_dir = _make_fake_pg_bin_dir(tmp_path / "pg19", major=19, include_psql=True)

    assert _native._probe_pg_version(tmp_path / "nonexistent") is None
    fail_pg = _write_exec_shim(tmp_path / "fail_pg", "import sys; sys.exit(1)")
    assert _native._probe_pg_version(fail_pg) is None

    assert (
        _native.find_native_pg_binaries(19, search_dirs=(empty_dir, bad_ver_dir, pg18_dir)) is None
    )
    found_no_psql = _native.find_native_pg_binaries(19, search_dirs=(pg19_no_psql,))
    assert found_no_psql is not None
    assert found_no_psql.psql is None

    found = _native.find_native_pg_binaries(19, search_dirs=(empty_dir, pg18_dir, pg19_dir))
    assert found is not None
    assert found.major == 19
    assert found.psql == pg19_dir / "psql"

    monkeypatch.setenv("PGDORM_NATIVE_PG_BIN", str(pg19_dir))
    monkeypatch.setattr(shutil, "which", lambda _name: str(pg19_dir / "postgres"))
    dirs = _native._default_search_dirs(19)
    assert dirs[0] == pg19_dir
    assert dirs.count(pg19_dir) == 1

    monkeypatch.delenv("PGDORM_NATIVE_PG_BIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert Path("/opt/homebrew/opt/postgresql@19/bin") in _native._default_search_dirs(19)

    with pytest.raises(RuntimeError, match="bad-step failed"):
        _native._run_checked([str(fail_pg)], label="bad-step")

    monkeypatch.setenv("PGDORM_PG_CACHE_DIR", str(tmp_path / "custom_cache"))
    assert _native._default_cache_root() == tmp_path / "custom_cache"
    monkeypatch.delenv("PGDORM_PG_CACHE_DIR")
    assert _native._default_cache_root() == Path.home() / ".cache" / "pgdorm"


def test_clone_cluster_dir_and_wait_for_ready_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "postgresql.conf").write_text("fsync = off\n", encoding="utf-8")
    (src / "postmaster.pid").write_text("999\n", encoding="utf-8")

    dst_darwin = tmp_path / "dst_darwin"
    _native._clone_cluster_dir(src, dst_darwin, platform="darwin")
    assert (dst_darwin / "postgresql.conf").is_file()
    assert not (dst_darwin / "postmaster.pid").exists()

    dst_fallback = tmp_path / "dst_fallback"
    dst_fallback.mkdir()
    with monkeypatch.context() as mp:
        mp.setattr(ctypes, "CDLL", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("no libc")))
        assert _native._darwin_clonefile(src, dst_fallback) is False
        _native._clone_cluster_dir(src, dst_fallback, platform="darwin")
    assert (dst_fallback / "postgresql.conf").is_file()

    cp_ok = _write_exec_shim(
        tmp_path / "cp_ok",
        "import shutil, sys; shutil.copytree(sys.argv[-2], sys.argv[-1])",
    )
    cp_fail = _write_exec_shim(tmp_path / "cp_fail", "import sys; sys.exit(1)")
    dst_lin_ok = tmp_path / "dst_lin_ok"
    with monkeypatch.context() as mp:
        mp.setattr(shutil, "which", lambda _n: str(cp_ok))
        _native._clone_cluster_dir(src, dst_lin_ok, platform="linux")
    assert (dst_lin_ok / "postgresql.conf").is_file()

    dst_lin_fail = tmp_path / "dst_lin_fail"
    with monkeypatch.context() as mp:
        mp.setattr(shutil, "which", lambda _n: str(cp_fail))
        _native._clone_cluster_dir(src, dst_lin_fail, platform="linux")
    assert (dst_lin_fail / "postgresql.conf").is_file()

    dst_no_cp = tmp_path / "dst_no_cp"
    with monkeypatch.context() as mp:
        mp.setattr(shutil, "which", lambda _n: None)
        _native._clone_cluster_dir(src, dst_no_cp, platform="linux")
    assert (dst_no_cp / "postgresql.conf").is_file()

    log_path = tmp_path / "pg.log"
    log_path.write_text("booting...", encoding="utf-8")
    dead_proc: Any = SimpleNamespace(poll=lambda: 1, returncode=1)
    with pytest.raises(RuntimeError, match="postgres exited early"):
        _native._wait_for_ready(dead_proc, log_path, timeout=0.1)

    hung_proc: Any = SimpleNamespace(poll=lambda: None, returncode=None)
    with pytest.raises(TimeoutError, match="Timed out waiting"):
        _native._wait_for_ready(hung_proc, log_path, timeout=0.02)
    assert _native._tail_log(tmp_path / "missing.log") == ""


def test_native_pg_cluster_lifecycle_cache_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    bin_dir = _make_fake_pg_bin_dir(tmp_path / "pg19_bin", major=19)
    bins = _native.find_native_pg_binaries(19, search_dirs=(bin_dir,))
    assert bins is not None
    cache_root = tmp_path / "cache"

    with monkeypatch.context() as mp:
        mp.setattr(_native, "find_native_pg_binaries", lambda _major: None)
        with pytest.raises(RuntimeError, match="Native PostgreSQL 19 binaries"):
            _native.NativePgCluster(major=19).start()

    bins_no_psql = _native.PgBinaries(
        major=19,
        version_line=bins.version_line,
        bin_dir=bins.bin_dir,
        initdb=bins.initdb,
        pg_ctl=bins.pg_ctl,
        postgres=bins.postgres,
        psql=None,
    )
    with pytest.raises(RuntimeError, match="lacks `psql`"):
        _native._bootstrap_stage_cluster(bins_no_psql, tmp_path / "st", "pw")

    # Fresh cold init when template_dir does not exist yet
    fresh_cache = tmp_path / "fresh_cache"
    fresh_tpl = _native._ensure_template_cluster(bins, cache_root=fresh_cache)
    assert fresh_tpl.is_dir()
    assert (fresh_tpl / ".new_session").read_text(encoding="utf-8") == "True"
    assert (fresh_tpl / ".stopped").is_file()
    assert "pg_ctl stop noise" not in capfd.readouterr().out
    assert _native._marker_is_current(fresh_tpl, bins) is True
    assert _native._marker_is_current(fresh_tpl, bins, password="other_password") is False
    assert "timezone = 'UTC'" in _native._FAST_PG_CONF
    assert "log_timezone = 'UTC'" in _native._FAST_PG_CONF

    # Corrupt marker causes stale template_dir replacement
    tpl_dir = cache_root / "pgcluster-19"
    assert _native._marker_is_current(tpl_dir, bins) is False
    tpl_dir.mkdir(parents=True)
    (tpl_dir / ".pgdorm_ready.json").write_text("{bad json", encoding="utf-8")
    assert _native._marker_is_current(tpl_dir, bins) is False

    with _native.NativePgCluster(
        major=19, auth="trust", cache_root=cache_root, binaries=bins
    ) as cluster:
        assert cluster.start() is cluster
        assert cluster.dsn.startswith("postgresql://postgres:pgdorm_test_password@127.0.0.1:")
        assert cluster.admin_dsn.endswith("/postgres")
        work_dir = cluster._work_dir
        assert work_dir is not None
        assert "trust" in (work_dir / "data" / "pg_hba.conf").read_text(encoding="utf-8")
    assert not work_dir.exists()
    pg_ctl_calls = (bin_dir / ".pg_ctl_calls").read_text(encoding="utf-8").splitlines()
    assert str(work_dir / "data") in pg_ctl_calls
    assert "pg_ctl stop noise" not in capfd.readouterr().out
    cluster.stop()

    assert _native._ensure_template_cluster(bins, cache_root=cache_root) == tpl_dir

    bad_dir = _make_fake_pg_bin_dir(tmp_path / "pg19_bad", major=19, postgres_behavior="exit_early")
    bad_bins = _native.find_native_pg_binaries(19, search_dirs=(bad_dir,))
    assert bad_bins is not None
    fail_cache = tmp_path / "fail_cache"
    with pytest.raises(RuntimeError, match="postgres exited early"):
        _native._ensure_template_cluster(bad_bins, cache_root=fail_cache)
    assert list(fail_cache.glob(".bootstrap-*.log")) == []

    with pytest.raises(RuntimeError, match="postgres exited early"):
        _native.NativePgCluster(
            major=19,
            cache_root=cache_root,
            binaries=_native.PgBinaries(
                major=19,
                version_line=bins.version_line,
                bin_dir=bad_bins.bin_dir,
                initdb=bad_bins.initdb,
                pg_ctl=bad_bins.pg_ctl,
                postgres=bad_bins.postgres,
                psql=bad_bins.psql,
            ),
        ).start()

    killed: list[bool] = []
    wait_calls = 0

    class _StubbornProc:
        def wait(self, timeout: float = 5.0) -> int:
            nonlocal wait_calls
            wait_calls += 1
            if wait_calls == 1:
                raise subprocess.TimeoutExpired(["postgres"], timeout)
            return 0

        def kill(self) -> None:
            killed.append(True)

    c_stub = _native.NativePgCluster(major=19, binaries=bins)
    c_stub._proc = cast(Any, _StubbornProc())
    c_stub.stop()
    assert killed == [True]


@dataclass(frozen=True, kw_only=True, slots=True)
class _FakeContainerOpts:
    status: str = "running"
    host_ip: str = "0.0.0.0"  # noqa: S104 — tests wildcard host normalization
    port: str = "55432"
    ready_after: int = 1
    db_ready_after: int = 1
    has_template: bool = False
    fail_bootstrap: bool = False
    fail_template: bool = False
    has_ports: bool = True


class _FakeDockerContainer:
    def __init__(self, cid: str, opts: _FakeContainerOpts | None = None) -> None:
        cfg = opts or _FakeContainerOpts()
        self.id = cid
        self.status = cfg.status
        self.started = False
        self._ready_checks = 0
        self._db_checks = 0
        self.cmds: list[tuple[str, ...]] = []
        self._cfg = cfg
        bindings = [{"HostIp": cfg.host_ip, "HostPort": cfg.port}] if cfg.has_ports else []
        self.attrs: Mapping[str, object] = {"NetworkSettings": {"Ports": {"5432/tcp": bindings}}}

    def start(self) -> None:
        self.started = True
        self.status = "running"

    def reload(self) -> None:
        return None

    def exec_run(self, cmd: Sequence[str]) -> tuple[int, bytes]:
        self.cmds.append(tuple(cmd))
        if cmd[0] == "pg_isready":
            self._ready_checks += 1
            return (0, b"ok") if self._ready_checks >= self._cfg.ready_after else (1, b"no")
        sql = str(cmd[-1])
        if "-tAc" in cmd and sql == "SELECT 1":
            self._db_checks += 1
            if self._db_checks >= self._cfg.db_ready_after:
                return (0, b"1\n")
            return (2, b'psql: error: FATAL:  database "pgdorm" does not exist\n')
        if "SELECT 1 FROM pg_database" in sql:
            return (0, b"1\n") if self._cfg.has_template else (0, b"\n")
        if "CREATE DATABASE pgdorm_template" in sql:
            return (1, b"tpl err") if self._cfg.fail_template else (0, b"CREATE DATABASE")
        return (1, b"boot err") if self._cfg.fail_bootstrap else (0, b"DO")


class _FakeDockerMod:
    def __init__(
        self,
        containers: list[_FakeDockerContainer],
        *,
        ping_ok: bool = True,
        ping_err: bool = False,
    ) -> None:
        self._containers = containers
        self._ping_ok = ping_ok
        self._ping_err = ping_err
        self.created: list[dict[str, object]] = []

    def from_env(self) -> object:
        mod = self

        class _ContainersApi:
            def list(
                self,
                *,
                all: bool = False,  # noqa: A002
                filters: Mapping[str, str] | None = None,
            ) -> Sequence[_FakeDockerContainer]:
                del all, filters
                return mod._containers

            def run(self, image: str, **kw: object) -> _FakeDockerContainer:
                mod.created.append({"image": image, **kw})
                return _FakeDockerContainer(
                    "new-cid", _FakeContainerOpts(host_ip="127.0.0.1", port="55439")
                )

        class _Client:
            containers = _ContainersApi()

            def ping(self) -> bool:
                if mod._ping_err:
                    raise RuntimeError("daemon down")
                return mod._ping_ok

            def close(self) -> None:
                return None

        return _Client()


def test_warm_docker_and_provider_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert hasattr(_warm._import_docker(), "from_env")
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "docker", None)
        with pytest.raises(ImportError, match="docker SDK"):
            _warm._import_docker()
        assert _warm.is_docker_available() is False

    with monkeypatch.context() as mp:
        mp.setattr(_warm, "_import_docker", lambda: _FakeDockerMod([], ping_ok=True))
        assert _warm.is_docker_available() is True
    with monkeypatch.context() as mp:
        mp.setattr(_warm, "_import_docker", lambda: _FakeDockerMod([], ping_err=True))
        assert _warm.is_docker_available() is False
    with monkeypatch.context() as mp:
        bad_mod = SimpleNamespace(
            from_env=lambda: (_ for _ in ()).throw(RuntimeError("socket missing"))
        )
        mp.setattr(_warm, "_import_docker", lambda: bad_mod)
        assert _warm.is_docker_available() is False

    with pytest.raises(RuntimeError, match="no published 5432/tcp"):
        _warm._extract_host_port(_FakeDockerContainer("c0", _FakeContainerOpts(has_ports=False)))
    with monkeypatch.context() as mp:
        mp.setattr(time, "sleep", lambda _s: None)
        never_ready = _FakeDockerContainer("c0", _FakeContainerOpts(ready_after=10**9))
        with pytest.raises(TimeoutError, match="warm PostgreSQL"):
            _warm._wait_container_ready(never_ready, "pgdorm", timeout=0.0)
    with pytest.raises(RuntimeError, match="Failed to bootstrap warm PG"):
        _warm._bootstrap_container(
            _FakeDockerContainer("c0", _FakeContainerOpts(fail_bootstrap=True)),
            "pgdorm",
            "SELECT 1;",
        )
    with pytest.raises(RuntimeError, match="Failed to create pgdorm_template"):
        _warm._bootstrap_container(
            _FakeDockerContainer("c0", _FakeContainerOpts(fail_template=True)), "pgdorm", None
        )

    stopped = _FakeDockerContainer(
        "stopped-id", _FakeContainerOpts(status="exited", ready_after=2, has_template=True)
    )
    with monkeypatch.context() as mp:
        mp.setattr(time, "sleep", lambda _s: None)
        mp.setattr(_warm, "_import_docker", lambda: _FakeDockerMod([stopped]))
        stop_fn, host, port, cid = _warm.start_warm_docker_pg(19, bootstrap_sql="SELECT 1;")
    assert stopped.started is True
    assert (host, port, cid) == ("127.0.0.1", 55432, "stopped-id")
    stop_fn()

    running = _FakeDockerContainer(
        "run-id", _FakeContainerOpts(status="running", has_template=True)
    )
    with monkeypatch.context() as mp:
        mp.setattr(_warm, "_import_docker", lambda: _FakeDockerMod([running]))
        _, _, _, cid2 = _warm.start_warm_docker_pg(19, bootstrap_sql=None)
    assert cid2 == "run-id"

    empty_mod = _FakeDockerMod([])
    with monkeypatch.context() as mp:
        mp.setattr(_warm, "_import_docker", lambda: empty_mod)
        _, host3, port3, cid3 = _warm.start_warm_docker_pg(19, bootstrap_sql=None)
    assert (host3, port3, cid3) == ("127.0.0.1", 55439, "new-cid")
    assert empty_mod.created[0]["labels"] == {_warm.WARM_DOCKER_LABEL: "19"}

    assert _prov.resolve_test_backend("auto") == "auto"
    assert _prov.resolve_test_backend("") == "auto"
    assert _prov.resolve_test_backend("native") == "native"
    assert _prov.resolve_test_backend("DOCKER") == "docker"
    with pytest.raises(ValueError, match="Invalid PGDORM_TEST_BACKEND"):
        _prov.resolve_test_backend("invalid")
    assert _prov.parse_pg_major_from_image("postgres:19-alpine") == 19
    assert _prov.parse_pg_major_from_image("custom/pg:latest") is None

    fake_bins = _native.find_native_pg_binaries(
        19, search_dirs=(_make_fake_pg_bin_dir(tmp_path / "pg19_prio", major=19),)
    )
    assert fake_bins is not None
    with monkeypatch.context() as mp:
        mp.setenv("PGDORM_PG_CACHE_DIR", str(tmp_path / "prio_cache"))
        mp.setattr(_prov, "find_native_pg_binaries", lambda _m: fake_bins)
        stop_nat, info_nat = _prov.start_local_postgres(19, backend="auto")
        assert info_nat.major_version == 19
        assert info_nat.container_id is None
        stop_nat()

    with monkeypatch.context() as mp:
        mp.setattr(_prov, "find_native_pg_binaries", lambda _m: None)
        with pytest.raises(RuntimeError, match="PGDORM_TEST_BACKEND=native requested"):
            _prov.start_local_postgres(19, backend="native")

    with monkeypatch.context() as mp:
        mp.delenv("PGDORM_FRESH_CONTAINER", raising=False)
        mp.setattr(_prov, "find_native_pg_binaries", lambda _m: None)
        mp.setattr(_prov, "is_docker_available", lambda: True)
        mp.setattr(
            _prov,
            "start_warm_docker_pg",
            lambda _m, **_kw: (lambda: None, "127.0.0.1", 55440, "warm-cid"),
        )
        # auto falls through to warm-docker when native binaries are absent
        stop_w, info_w = _prov.start_local_postgres(19, backend="auto")
        assert (info_w.port, info_w.container_id) == (55440, "warm-cid")
        stop_w()
        stop_wd, info_wd = _prov.start_local_postgres(19, backend="docker")
        assert info_wd.container_id == "warm-cid"
        stop_wd()

    ephemeral_commands: list[str] = []

    class _FakeEphemeralCtr:
        def __init__(
            self, *, fail_boot: bool = False, fail_tpl: bool = False, **_kw: object
        ) -> None:
            self.username = "postgres"
            self.password = "pgdorm_test_password"
            self.dbname = "pgdorm"
            self.port = 5432
            self.stopped = False
            self._fail_boot = fail_boot
            self._fail_tpl = fail_tpl

        def with_command(self, command: str) -> Self:
            ephemeral_commands.append(command)
            return self

        def start(self) -> Self:
            return self

        def stop(self, *args: object, **kwargs: object) -> None:
            del args, kwargs
            self.stopped = True

        def __enter__(self) -> Self:
            return self

        def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
            del exc_type, exc_val, exc_tb

        def get_connection_url(self, *args: object, **kwargs: object) -> str:
            del args, kwargs
            return "postgresql://postgres:pgdorm_test_password@127.0.0.1:55441/pgdorm"

        def get_container_host_ip(self) -> str:
            return "127.0.0.1"

        def get_exposed_port(self, port: int | str) -> str:
            del port
            return "55441"

        def get_wrapped_container(self) -> object:
            return SimpleNamespace(id="eph-cid")

        def exec(self, command: list[str] | str) -> tuple[int, bytes]:
            text = " ".join(command) if isinstance(command, list) else command
            if "pgdorm_template" in text:
                return (1, b"tpl fail") if self._fail_tpl else (0, b"ok")
            return (1, b"boot fail") if self._fail_boot else (0, b"ok")

    with monkeypatch.context() as mp:
        mp.setattr(_ctr, "_import_postgres_container_cls", lambda: _FakeEphemeralCtr)
        stop_e, info_e = _prov.start_local_postgres(
            18, backend="docker", fresh_container=True, bootstrap_sql="SELECT 1;"
        )
        assert (info_e.port, info_e.container_id) == (55441, "eph-cid")
        assert ephemeral_commands[-1] == _prov._EPHEMERAL_PG_CMD
        stop_e()

        stop_e2, info_e2 = _prov.start_local_postgres(
            18, backend="docker", fresh_container=True, bootstrap_sql=None
        )
        assert info_e2.port == 55441
        stop_e2()

        url_custom, stop_custom = _prov._default_starter("custom/pg:latest", None)
        assert url_custom.startswith("postgresql://")
        stop_custom()

        lazy_fail_boot = _ctr._LazyPostgresContainer(
            cls=lambda **_kw: _FakeEphemeralCtr(fail_boot=True),
            image="postgres:18-alpine",
            username="postgres",
            password="pw",
            dbname="pgdorm",
            command=None,
        )
        with pytest.raises(RuntimeError, match="Failed to bootstrap ephemeral PG"):
            _prov._bootstrap_ephemeral_pg(lazy_fail_boot, "SELECT 1;")

        lazy_fail_tpl = _ctr._LazyPostgresContainer(
            cls=lambda **_kw: _FakeEphemeralCtr(fail_tpl=True),
            image="postgres:18-alpine",
            username="postgres",
            password="pw",
            dbname="pgdorm",
            command=None,
        )
        with pytest.raises(RuntimeError, match="Failed to create pgdorm_template"):
            _prov._bootstrap_ephemeral_pg(lazy_fail_tpl, "SELECT 1;")

        # Custom command or custom-image major mismatch bypasses native PG startup
        def _fail_native(*_a: object, **_kw: object) -> object:
            raise AssertionError("_try_start_native_pg must not be called")

        mp.setattr(_prov, "_try_start_native_pg", _fail_native)
        stop_cmd, info_cmd = _prov.start_local_postgres(
            19, backend="auto", command="-c work_mem=16MB", bootstrap_sql=None
        )
        assert info_cmd.port == 55441
        assert ephemeral_commands[-1] == "-c work_mem=16MB"
        stop_cmd()
        stop_img, info_img = _prov.start_local_postgres(
            19, backend="auto", image="pgvector/pgvector:pg18", bootstrap_sql=None
        )
        assert info_img.port == 55441
        stop_img()

        # _release_shared_pg waits for remaining peer worker then stops cleanly
        sp = tmp_path / "shared_wait.json"
        sp.write_text(
            _ctr._SharedPgState(
                dsn="postgresql://u@127.0.0.1:1/db", owner="gw0", workers=("gw0", "gw1")
            ).to_json(),
            encoding="utf-8",
        )
        release_stopped: list[bool] = []

        def _fake_sleep(_dt: float) -> None:
            sp.write_text(
                _ctr._SharedPgState(
                    dsn="postgresql://u@127.0.0.1:1/db", owner="gw0", workers=()
                ).to_json(),
                encoding="utf-8",
            )

        mp.setattr(_ctr.time, "sleep", _fake_sleep)
        _ctr._release_worker(
            sp,
            _ctr._acquire_file_lock(tmp_path / "shared_wait.lock"),
            "gw0",
            lambda: release_stopped.append(True),
        )
        assert release_stopped == [True]
        assert not sp.exists()


def test_stdlib_file_lock_works_without_filelock_and_serializes_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NativePgCluster and shared-PG locks use stdlib locking without requiring `filelock`."""
    import threading

    monkeypatch.setitem(sys.modules, "filelock", None)
    lock_path = tmp_path / "nested" / "pgdorm.lock"
    entered = threading.Event()
    order: list[str] = []

    def _contender() -> None:
        entered.wait(timeout=3.0)
        with _ctr._acquire_file_lock(lock_path):
            order.append("second")

    t = threading.Thread(target=_contender, daemon=True)
    with _native._acquire_cache_lock(lock_path):
        order.append("first-start")
        t.start()
        entered.set()
        threading.Event().wait(0.05)
        order.append("first-end")
    t.join(timeout=3.0)
    assert not t.is_alive()
    assert order == ["first-start", "first-end", "second"]

    # Windows msvcrt locking path and lock-failure fd cleanup.
    win_calls: list[tuple[int, int, int]] = []
    fake_msvcrt = SimpleNamespace(
        LK_LOCK=1,
        LK_UNLCK=0,
        locking=lambda fd, mode, nbytes: win_calls.append((fd, mode, nbytes)),
    )
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    win_file = tmp_path / "win.lock"
    win_file.write_bytes(b"\0")
    with win_file.open("r+b") as fh:
        _native._flock_fd(fh.fileno(), lock=True, platform="win32")
        _native._flock_fd(fh.fileno(), lock=False, platform="win32")
    assert [(m, n) for _, m, n in win_calls] == [(1, 1), (0, 1)]

    def _boom_lock(fd: int, *, lock: bool, platform: str | None = None) -> None:
        raise OSError("simulated lock failure")

    monkeypatch.setattr(_native, "_flock_fd", _boom_lock)
    with (
        pytest.raises(OSError, match="simulated lock failure"),
        _native._acquire_cache_lock(tmp_path / "fail.lock"),
    ):
        pass  # pragma: no cover


def test_wait_container_ready_verifies_tcp_and_target_db(monkeypatch: pytest.MonkeyPatch) -> None:
    container = _FakeDockerContainer(
        "init-race",
        _FakeContainerOpts(ready_after=1, db_ready_after=2),
    )
    with monkeypatch.context() as mp:
        mp.setattr(time, "sleep", lambda _s: None)
        _warm._wait_container_ready(container, "pgdorm", timeout=5.0)
    assert container.cmds == [
        ("pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", "pgdorm"),
        ("psql", "-U", "postgres", "-d", "pgdorm", "-tAc", "SELECT 1"),
        ("pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", "pgdorm"),
        ("psql", "-U", "postgres", "-d", "pgdorm", "-tAc", "SELECT 1"),
    ]
