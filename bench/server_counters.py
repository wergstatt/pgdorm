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


def _discover_native_pg_pids(dsn: str) -> tuple[int, ...]:
    """Return all local native postgres PIDs if the DSN points to a user-owned macOS postgres."""
    try:
        psycopg = importlib.import_module("psycopg")
        with psycopg.connect(dsn, autocommit=True) as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_backend_pid()")
            row = cur.fetchone()
            if not row:
                return ()
            backend_pid = int(row[0])
            if read_pid_instructions(backend_pid) is None:
                return ()
            if "postgres" not in _ps_comm(backend_pid).lower():
                return ()
            cur.execute("SELECT pid FROM pg_stat_activity WHERE pid IS NOT NULL")
            pids = {int(r[0]) for r in cur.fetchall()}
    except Exception:  # noqa: BLE001 — optional best-effort probe
        return ()

    # Include postmaster parent and any auxiliary children sharing the same postmaster.
    try:
        ppid_out = subprocess.check_output(
            ["ps", "-p", str(backend_pid), "-o", "ppid="], text=True
        ).strip()
        ppid = int(ppid_out)
        if ppid > 1 and "postgres" in _ps_comm(ppid).lower():
            pids.add(ppid)
            ps_all = subprocess.check_output(["ps", "-axo", "pid=,ppid="], text=True)
            for line in ps_all.splitlines():
                parts = line.split()
                if len(parts) == 2 and int(parts[1]) == ppid:
                    pids.add(int(parts[0]))
    except OSError, ValueError, subprocess.CalledProcessError:
        pass

    return tuple(sorted(p for p in pids if read_pid_instructions(p) is not None))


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

    __slots__ = ("_pids",)

    def __init__(self, dsn: str) -> None:
        host = (urlparse(dsn).hostname or "127.0.0.1").lower()
        if not has_hw_counters() or host not in _LOCAL_HOSTS:
            self._pids: tuple[int, ...] = ()
            return
        native = _discover_native_pg_pids(dsn)
        self._pids = native or _discover_vm_pids()

    @property
    def active(self) -> bool:
        return bool(self._pids)

    def read_instructions(self) -> int | None:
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
