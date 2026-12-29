"""Local native PostgreSQL 18/19 cluster discovery, cached template bootstrap, and fast cloning."""

import atexit
import ctypes
import hashlib
import importlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import IO, Literal, Protocol, Self, runtime_checkable

NATIVE_PG_TEST_PASSWORD = "pgdorm_test_password"  # noqa: S105 — ephemeral local test cluster default

# Extensions & test roles installed once into the cached template cluster so catalog transcripts
# (`pg_extension` row counts) never depend on test order or xdist scheduling.
BOOTSTRAP_SQL = """
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pgdorm_rls_user') THEN
        CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bench_rls_user') THEN
        CREATE ROLE bench_rls_user NOLOGIN NOBYPASSRLS;
    END IF;
    GRANT pg_read_all_data, pg_write_all_data TO pgdorm_rls_user;
    GRANT pg_read_all_data, pg_write_all_data TO bench_rls_user;
    ALTER DEFAULT PRIVILEGES FOR ROLE postgres
        GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO pgdorm_rls_user;
    ALTER DEFAULT PRIVILEGES FOR ROLE postgres
        GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO bench_rls_user;
    IF NOT EXISTS (SELECT 1 FROM pg_foreign_data_wrapper WHERE fdwname = 'pgdorm_noop_fdw') THEN
        CREATE FOREIGN DATA WRAPPER pgdorm_noop_fdw;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_foreign_server WHERE srvname = 'pgdorm_noop_srv') THEN
        CREATE SERVER pgdorm_noop_srv FOREIGN DATA WRAPPER pgdorm_noop_fdw;
    END IF;
END $$;
""".strip()

_PG_VERSION_RE = re.compile(r"\(PostgreSQL\)\s+(\d+)")
_READY_BYTES = b"database system is ready to accept connections"
_FAST_PG_CONF = (
    "\n# pgdorm ephemeral test cluster settings\n"
    "fsync = off\nsynchronous_commit = off\nfull_page_writes = off\n"
    "checkpoint_timeout = 1h\nmax_wal_size = 2GB\nshared_buffers = 128MB\n"
    "max_connections = 200\nlisten_addresses = '127.0.0.1'\nunix_socket_directories = ''\n"
    "timezone = 'UTC'\nlog_timezone = 'UTC'\n"
    "shared_preload_libraries = 'pg_stat_statements'\n"
    "pg_stat_statements.track = 'all'\npg_stat_statements.max = 20000\n"
    "logging_collector = off\n"
)
_BOOTSTRAP_SHA = hashlib.sha256(f"{BOOTSTRAP_SQL}\n{_FAST_PG_CONF}".encode()).hexdigest()[:16]


@dataclass(frozen=True, kw_only=True, slots=True)
class PgBinaries:
    """Resolved native PostgreSQL executable paths for a specific major version."""

    major: int
    version_line: str
    bin_dir: Path
    initdb: Path
    pg_ctl: Path
    postgres: Path
    psql: Path | None = None


def _default_search_dirs(major: int) -> tuple[Path, ...]:
    candidates: list[Path] = []
    if env_dir := os.environ.get("PGDORM_NATIVE_PG_BIN"):
        candidates.append(Path(env_dir))
    if found := shutil.which("postgres"):
        candidates.append(Path(found).resolve().parent)
    candidates.extend(
        (
            Path(f"/opt/homebrew/opt/postgresql@{major}/bin"),
            Path(f"/usr/local/opt/postgresql@{major}/bin"),
            Path(f"/usr/lib/postgresql/{major}/bin"),
        )
    )
    return tuple(dict.fromkeys(candidates))


def _probe_pg_version(postgres_bin: Path) -> tuple[int, str] | None:
    try:
        res = subprocess.run(  # noqa: S603 — resolved native postgres binary
            [str(postgres_bin), "--version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5.0,
        )
    except OSError, subprocess.SubprocessError:
        return None
    if res.returncode != 0:
        return None
    line = res.stdout.strip()
    match = _PG_VERSION_RE.search(line)
    return (int(match.group(1)), line) if match is not None else None


def _is_exec_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def find_native_pg_binaries(
    major: int,
    *,
    search_dirs: Sequence[Path] | None = None,
) -> PgBinaries | None:
    """Discover native `initdb`, `pg_ctl`, and `postgres` matching PostgreSQL `major`."""
    dirs = tuple(search_dirs) if search_dirs is not None else _default_search_dirs(major)
    for bin_dir in dirs:
        initdb, pg_ctl, postgres = bin_dir / "initdb", bin_dir / "pg_ctl", bin_dir / "postgres"
        if not (_is_exec_file(initdb) and _is_exec_file(pg_ctl) and _is_exec_file(postgres)):
            continue
        probed = _probe_pg_version(postgres)
        if probed is None or probed[0] != major:
            continue
        psql = bin_dir / "psql"
        return PgBinaries(
            major=major,
            version_line=probed[1],
            bin_dir=bin_dir,
            initdb=initdb,
            pg_ctl=pg_ctl,
            postgres=postgres,
            psql=psql if _is_exec_file(psql) else None,
        )
    return None


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _hba_content(auth: Literal["scram-sha-256", "trust"]) -> str:
    return f"host all all 127.0.0.1/32 {auth}\nhost all all ::1/128 {auth}\n"


def _run_checked(cmd: Sequence[str], *, label: str) -> None:
    res = subprocess.run(  # noqa: S603 — resolved native PG executable
        list(cmd), capture_output=True, text=True, check=False
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise RuntimeError(f"{label} failed (exit {res.returncode}): {detail}")


def _tail_log(log_path: Path) -> str:
    return (
        log_path.read_text(encoding="utf-8", errors="replace")[-1000:] if log_path.is_file() else ""
    )


def _wait_for_ready(proc: subprocess.Popen[bytes], log_path: Path, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if log_path.is_file() and _READY_BYTES in log_path.read_bytes():
            return
        if proc.poll() is not None:
            raise RuntimeError(
                f"postgres exited early (code {proc.returncode}): {_tail_log(log_path)}"
            )
        time.sleep(0.005)
    raise TimeoutError(f"Timed out waiting for native postgres readiness: {_tail_log(log_path)}")


def _stop_postgres_proc(
    proc: subprocess.Popen[bytes],
    *,
    pg_ctl: Path | None,
    data_dir: Path | None,
    mode: Literal["fast", "immediate"],
    timeout: float,
) -> None:
    if pg_ctl is not None and data_dir is not None and data_dir.is_dir():
        subprocess.run(  # noqa: S603 — resolved native pg_ctl binary
            [str(pg_ctl), "-D", str(data_dir), "-m", mode, "-w", "-t", str(int(timeout)), "stop"],
            capture_output=True,
            check=False,
        )
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5.0)


def _darwin_clonefile(src: Path, dst: Path) -> bool:
    try:
        libc = ctypes.CDLL("libSystem.B.dylib", use_errno=True)
        clonefile = libc.clonefile
        clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        clonefile.restype = ctypes.c_int
        return int(clonefile(os.fsencode(src), os.fsencode(dst), 0)) == 0
    except OSError, AttributeError:
        return False


def _clone_cluster_dir(src: Path, dst: Path, *, platform: str | None = None) -> None:
    active_platform = sys.platform if platform is None else platform
    cloned = False
    if active_platform == "darwin":
        cloned = _darwin_clonefile(src, dst)
    elif cp_bin := shutil.which("cp"):
        res = subprocess.run(  # noqa: S603 — resolved POSIX cp on Linux
            [cp_bin, "-a", "--reflink=auto", str(src), str(dst)],
            capture_output=True,
            check=False,
        )
        cloned = res.returncode == 0
    if not cloned:
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst)
    dst.chmod(0o700)
    (dst / "postmaster.pid").unlink(missing_ok=True)


@runtime_checkable
class _MsvcrtProto(Protocol):
    LK_LOCK: int
    LK_UNLCK: int

    def locking(self, fd: int, mode: int, nbytes: int, /) -> None: ...


def _flock_fd(fd: int, *, lock: bool, platform: str | None = None) -> None:
    if (sys.platform if platform is None else platform) == "win32":
        mod: object = importlib.import_module("msvcrt")
        assert isinstance(mod, _MsvcrtProto)
        os.lseek(fd, 0, os.SEEK_SET)
        mod.locking(fd, mod.LK_LOCK if lock else mod.LK_UNLCK, 1)
        return
    import fcntl  # noqa: PLC0415

    fcntl.flock(fd, fcntl.LOCK_EX if lock else fcntl.LOCK_UN)


class _PathFileLock:
    """Cross-platform stdlib file lock (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows)."""

    __slots__ = ("_fd", "_path")

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: int | None = None

    def __enter__(self) -> Self:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            _flock_fd(fd, lock=True)
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        fd = self._fd
        self._fd = None
        assert fd is not None
        try:
            _flock_fd(fd, lock=False)
        finally:
            os.close(fd)


def _acquire_cache_lock(lock_path: Path) -> AbstractContextManager[object]:
    return _PathFileLock(lock_path)


def _default_cache_root() -> Path:
    if env_dir := os.environ.get("PGDORM_PG_CACHE_DIR"):
        return Path(env_dir)
    return Path.home() / ".cache" / "pgdorm"


def _password_sha(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()[:16]


def _marker_is_current(
    template_dir: Path,
    bins: PgBinaries,
    password: str = NATIVE_PG_TEST_PASSWORD,
) -> bool:
    marker = template_dir / ".pgdorm_ready.json"
    if not marker.is_file():
        return False
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return False
    return (
        isinstance(data, dict)
        and data.get("version") == bins.version_line
        and data.get("bootstrap_sha") == _BOOTSTRAP_SHA
        and data.get("password_sha") == _password_sha(password)
    )


def _postgres_env() -> dict[str, str]:
    """Return an env with `LC_ALL` set so macOS postmaster stays single-threaded."""
    return {**os.environ, "LC_ALL": os.environ.get("LC_ALL") or "C"}


def _bootstrap_stage_cluster(bins: PgBinaries, stage_dir: Path, password: str) -> None:
    if bins.psql is None:
        raise RuntimeError(f"Native PostgreSQL {bins.major} bin dir {bins.bin_dir} lacks `psql`.")
    _run_checked(
        [
            str(bins.initdb), "-D", str(stage_dir), "-U", "postgres",
            "--no-sync", "--auth=trust", "-E", "UTF8", "--locale=C",
        ],
        label="initdb",
    )  # fmt: skip
    with (stage_dir / "postgresql.conf").open("a", encoding="utf-8") as conf:
        conf.write(_FAST_PG_CONF)
    (stage_dir / "pg_hba.conf").write_text(_hba_content("trust"), encoding="utf-8")

    port = _find_free_port()
    log_path = stage_dir.parent / f".bootstrap-{uuid.uuid4().hex[:8]}.log"
    try:
        with log_path.open("wb") as log_f:
            proc = subprocess.Popen(  # noqa: S603 — resolved native postgres binary
                [
                    str(bins.postgres),
                    "-F",
                    "-D",
                    str(stage_dir),
                    "-p",
                    str(port),
                    "-h",
                    "127.0.0.1",
                ],
                stdout=log_f,
                stderr=log_f,
                env=_postgres_env(),
                start_new_session=True,
            )
            try:
                _wait_for_ready(proc, log_path)
                base_psql = [
                    str(bins.psql), "-h", "127.0.0.1", "-p", str(port),
                    "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-X", "-q",
                ]  # fmt: skip
                escaped_pw = password.replace("'", "''")
                _run_checked(
                    [
                        *base_psql, "-d", "postgres",
                        "-c", f"ALTER USER postgres WITH PASSWORD '{escaped_pw}';",
                        "-c", "CREATE DATABASE pgdorm;",
                    ],
                    label="psql init role/db",
                )  # fmt: skip
                _run_checked(
                    [*base_psql, "-d", "pgdorm", "-c", BOOTSTRAP_SQL],
                    label="psql bootstrap extensions",
                )
                _run_checked(
                    [
                        *base_psql,
                        "-d",
                        "postgres",
                        "-c",
                        "CREATE DATABASE pgdorm_template TEMPLATE pgdorm STRATEGY = FILE_COPY;",
                    ],
                    label="psql create pgdorm_template",
                )
            finally:
                _stop_postgres_proc(
                    proc, pg_ctl=bins.pg_ctl, data_dir=stage_dir, mode="fast", timeout=10.0
                )
    finally:
        log_path.unlink(missing_ok=True)
    (stage_dir / "pg_hba.conf").write_text(_hba_content("scram-sha-256"), encoding="utf-8")
    (stage_dir / ".pgdorm_ready.json").write_text(
        json.dumps(
            {
                "version": bins.version_line,
                "bootstrap_sha": _BOOTSTRAP_SHA,
                "password_sha": _password_sha(password),
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )


def _ensure_template_cluster(
    bins: PgBinaries,
    *,
    cache_root: Path | None = None,
    password: str = NATIVE_PG_TEST_PASSWORD,
) -> Path:
    root = _default_cache_root() if cache_root is None else cache_root
    root.mkdir(parents=True, exist_ok=True)
    template_dir = root / f"pgcluster-{bins.major}"
    with _acquire_cache_lock(root / f"pgcluster-{bins.major}.lock"):
        if _marker_is_current(template_dir, bins, password):
            return template_dir
        stage_dir = root / f".pgcluster-{bins.major}.init.{uuid.uuid4().hex[:8]}"
        try:
            _bootstrap_stage_cluster(bins, stage_dir, password)
            if template_dir.exists():
                shutil.rmtree(template_dir)
            stage_dir.rename(template_dir)
        except BaseException:
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise
        return template_dir


class NativePgCluster:
    """Fast local PostgreSQL cluster cloned via APFS CoW / `cp -a` on an ephemeral TCP port."""

    __slots__ = (
        "_atexit_registered", "_binaries", "_cache_root", "_log_file", "_proc", "_work_dir",
        "auth", "database", "host", "major", "password", "port", "user",
    )  # fmt: skip

    def __init__(
        self,
        *,
        major: int = 19,
        auth: Literal["scram-sha-256", "trust"] = "scram-sha-256",
        database: str = "pgdorm",
        user: str = "postgres",
        password: str = NATIVE_PG_TEST_PASSWORD,
        cache_root: Path | None = None,
        binaries: PgBinaries | None = None,
    ) -> None:
        self.major, self.auth = major, auth
        self.database, self.user, self.password = database, user, password
        self.host, self.port = "127.0.0.1", 0
        self._cache_root, self._binaries = cache_root, binaries
        self._work_dir: Path | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_file: IO[bytes] | None = None
        self._atexit_registered = False

    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"

    @property
    def admin_dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/postgres"

    def start(self) -> Self:
        if self._proc is not None:
            return self
        bins = self._binaries or find_native_pg_binaries(self.major)
        if bins is None:
            raise RuntimeError(
                f"Native PostgreSQL {self.major} binaries (`initdb`, `pg_ctl`, `postgres`) "
                "were not found on PATH or standard install prefixes."
            )
        self._binaries = bins
        template_dir = _ensure_template_cluster(
            bins, cache_root=self._cache_root, password=self.password
        )
        work_dir = Path(tempfile.mkdtemp(prefix=f"pgdorm-pg-{self.major}-"))
        data_dir, log_path = work_dir / "data", work_dir / "pg.log"
        self._work_dir = work_dir
        try:
            _clone_cluster_dir(template_dir, data_dir)
            if self.auth != "scram-sha-256":
                (data_dir / "pg_hba.conf").write_text(_hba_content(self.auth), encoding="utf-8")
            self.port = _find_free_port()
            log_file = log_path.open("wb")
            self._log_file = log_file
            self._proc = subprocess.Popen(  # noqa: S603 — resolved native postgres binary
                [
                    str(bins.postgres), "-F", "-D", str(data_dir),
                    "-p", str(self.port), "-h", self.host,
                ],
                stdout=log_file,
                stderr=log_file,
                env=_postgres_env(),
                start_new_session=True,
            )  # fmt: skip
            _wait_for_ready(self._proc, log_path)
        except BaseException:
            self.stop()
            raise
        atexit.register(self.stop)
        self._atexit_registered = True
        return self

    def stop(self) -> None:
        if self._atexit_registered:
            atexit.unregister(self.stop)
            self._atexit_registered = False
        proc, self._proc = self._proc, None
        work_dir, self._work_dir = self._work_dir, None
        log_file, self._log_file = self._log_file, None
        bins = self._binaries
        if proc is not None:
            _stop_postgres_proc(
                proc,
                pg_ctl=bins.pg_ctl if bins is not None else None,
                data_dir=(work_dir / "data") if work_dir is not None else None,
                mode="immediate",
                timeout=5.0,
            )
        if log_file is not None:
            log_file.close()
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)
        self.port = 0

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.stop()
