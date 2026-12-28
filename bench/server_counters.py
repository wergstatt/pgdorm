"""PostgreSQL server hardware instruction and pg_stat_statements time readers."""

import importlib
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from bench.metrics import has_hw_counters, read_pid_instructions

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_VM_COMM_PATTERNS: tuple[str, ...] = (
    "com.apple.Virtualization.VirtualMachine",
    "OrbStack Helper (VM)",
    "qemu-system-",
    "vz",
)


def _ps_comm(pid: int) -> str:
    try:
        out = subprocess.check_output(["ps", "-p", str(pid), "-o", "comm="], text=True)
        return out.strip()
    except OSError, subprocess.CalledProcessError:
        return ""


def _discover_native_postmaster_pid(dsn: str) -> int | None:
    """Return the local native postgres postmaster PID if reachable and readable."""
    try:
        psycopg = importlib.import_module("psycopg")
        with psycopg.connect(dsn, autocommit=True) as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_backend_pid()")
            row = cur.fetchone()
            if not row:
                return None
            backend_pid = int(row[0])
            if read_pid_instructions(backend_pid) is None:
                return None
            if "postgres" not in _ps_comm(backend_pid).lower():
                return None
        ppid_out = subprocess.check_output(
            ["ps", "-p", str(backend_pid), "-o", "ppid="], text=True
        ).strip()
        ppid = int(ppid_out)
        if ppid > 1 and "postgres" in _ps_comm(ppid).lower():
            return ppid
    except Exception:  # noqa: BLE001 — optional best-effort probe
        return None
    return None


def _live_tree_pids(postmaster_pid: int) -> tuple[int, ...]:
    pids = {postmaster_pid}
    try:
        ps_all = subprocess.check_output(["ps", "-axo", "pid=,ppid="], text=True)
        for line in ps_all.splitlines():
            parts = line.split()
            if len(parts) == 2 and int(parts[1]) == postmaster_pid:
                pids.add(int(parts[0]))
    except OSError, ValueError, subprocess.CalledProcessError:
        pass
    return tuple(sorted(pids))


def _matches_vm_comm(comm: str) -> bool:
    for pat in _VM_COMM_PATTERNS:
        if pat == "vz":
            if comm == "vz" or comm.endswith("/vz"):
                return True
        elif pat in comm:
            return True
    return False


def _discover_vm_pids() -> tuple[int, ...]:
    """Scan local processes for user-owned Linux VM hypervisor PIDs hosting Docker containers."""
    try:
        out = subprocess.check_output(["ps", "-axo", "pid=,comm="], text=True)
    except OSError, subprocess.CalledProcessError:
        return ()
    pids: list[int] = []
    for line in out.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        if len(parts) != 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        if _matches_vm_comm(parts[1]) and read_pid_instructions(pid) is not None:
            pids.append(pid)
    return tuple(sorted(pids))


class ServerInstructionReader:
    """Read retired hardware CPU instructions for a local PostgreSQL server or Docker Linux VM."""

    __slots__ = ("_pids", "_postmaster_pid")

    def __init__(self, dsn: str) -> None:
        host = (urlparse(dsn).hostname or "127.0.0.1").lower()
        if not has_hw_counters() or host not in _LOCAL_HOSTS:
            self._postmaster_pid: int | None = None
            self._pids: tuple[int, ...] = ()
            return
        self._postmaster_pid = _discover_native_postmaster_pid(dsn)
        self._pids = () if self._postmaster_pid is not None else _discover_vm_pids()

    @property
    def active(self) -> bool:
        return self._postmaster_pid is not None or bool(self._pids)

    def read_instructions(self) -> int | None:
        if self._postmaster_pid is not None:
            total = 0
            for pid in _live_tree_pids(self._postmaster_pid):
                val = read_pid_instructions(pid)
                if val is not None:
                    total += val
            return total
        if not self._pids:
            return None
        total = 0
        for pid in self._pids:
            val = read_pid_instructions(pid)
            if val is None:
                return None
            total += val
        return total


class ServerTimeReader:
    """Optional PostgreSQL total_exec_time reader via pg_stat_statements (outside timed calls)."""

    __slots__ = ("_conn",)

    def __init__(self, dsn: str) -> None:
        self._conn: Any = None
        try:
            psycopg = importlib.import_module("psycopg")
            conn = psycopg.connect(dsn, autocommit=True)
            with conn.cursor() as cur:
                cur.execute("SELECT COALESCE(SUM(total_exec_time), 0) FROM pg_stat_statements")
                cur.fetchone()
            self._conn = conn
        except Exception:  # noqa: BLE001 — optional pg_stat_statements probe
            self._conn = None

    def read_ms(self) -> float | None:
        if self._conn is None:
            return None
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT COALESCE(SUM(total_exec_time), 0)::double precision "
                    "FROM pg_stat_statements "
                    "WHERE toplevel AND query NOT ILIKE '%pg_stat_statements%'"
                )
                row = cur.fetchone()
                return float(row[0]) if row and row[0] is not None else None
        except Exception:  # noqa: BLE001 — optional pg_stat_statements probe
            return None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ServerProbes:
    read_ms: Callable[[], float | None]
    read_instr: Callable[[], int | None]
