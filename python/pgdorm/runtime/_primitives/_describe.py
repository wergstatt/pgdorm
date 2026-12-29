"""Zero-execution PostgreSQL wire `Parse` + `Describe('S')` + `Close('S')` primitives."""

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Protocol

from pgdorm.runtime._primitives._driver_conn import PgConnection
from pgdorm.runtime._primitives._errors import translate_wire_error
from pgdorm.runtime._primitives._wire_types import PgErrorFields


@dataclass(frozen=True, kw_only=True, slots=True)
class ParamDesc:
    """Server-inferred PostgreSQL parameter metadata from `ParameterDescription`."""

    position: int
    oid: int
    pg_type: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class DescribedColumn:
    """Server-inferred PostgreSQL output column metadata from `RowDescription`."""

    name: str
    oid: int
    table_oid: int = 0
    column_id: int = 0
    type_modifier: int = -1
    nullable: bool | None = None
    pg_type: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryDescription:
    """Zero-execution PostgreSQL `Describe` result for a single compiled statement."""

    sql: str
    shape_hash: int | None = None
    params: tuple[ParamDesc, ...] = ()
    columns: tuple[DescribedColumn, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class PreparedContractIssue:
    """Single contract failure discovered during `pool.verify_prepared()`."""

    label: str
    sql: str
    message: str
    sqlstate: str | None = None
    shape_hash: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class PreparedVerifyReport:
    """Summary of zero-execution `Describe` verification across prepared queries."""

    checked: int
    issues: tuple[PreparedContractIssue, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.issues

    def format_text(self) -> str:
        if self.ok:
            return f"Verified {self.checked} prepared query(ies): all OK."
        lines = [
            f"Verified {self.checked} prepared query(ies): {len(self.issues)} issue(s) found."
        ]
        for issue in self.issues:
            code = f" [{issue.sqlstate}]" if issue.sqlstate else ""
            lines.append(f"  - {issue.label}{code}: {issue.message}")
        return "\n".join(lines)

    def assert_ok(self) -> None:
        if not self.ok:
            raise AssertionError(self.format_text())


@dataclass(frozen=True, kw_only=True, slots=True)
class RawDescribeOutcome:
    """Low-level `Describe` outcome before catalog enrichment."""

    params: tuple[int, ...] = ()
    columns: tuple[tuple[str, int, int, int, int], ...] = ()
    error: PgErrorFields | None = None


class _RawPgResultProto(Protocol):
    @property
    def status(self) -> int: ...
    @property
    def nparams(self) -> int: ...
    @property
    def nfields(self) -> int: ...
    @property
    def error_message(self) -> bytes: ...
    def param_type(self, param_number: int, /) -> int: ...
    def fname(self, column_number: int, /) -> bytes | None: ...
    def ftype(self, column_number: int, /) -> int: ...
    def ftable(self, column_number: int, /) -> int: ...
    def ftablecol(self, column_number: int, /) -> int: ...
    def fmod(self, column_number: int, /) -> int: ...
    def error_field(self, fieldcode: int, /) -> bytes | None: ...


class _RawPgConnProto(Protocol):
    def enter_pipeline_mode(self) -> None: ...
    def exit_pipeline_mode(self) -> None: ...
    def send_prepare(
        self, name: bytes, command: bytes, param_types: Sequence[int] | None = None
    ) -> None: ...
    def send_describe_prepared(self, name: bytes) -> None: ...
    def send_close_prepared(self, name: bytes) -> None: ...
    def pipeline_sync(self) -> None: ...
    def consume_input(self) -> None: ...
    def is_busy(self) -> int: ...
    def get_result(self) -> _RawPgResultProto | None: ...
    def notifies(self) -> object | None: ...
    def flush(self) -> int: ...


def _diag_text(res: _RawPgResultProto, code: int) -> str | None:
    raw = res.error_field(code)
    return raw.decode("utf-8", errors="replace") if raw is not None else None


def _extract_result_error(res: _RawPgResultProto) -> PgErrorFields:
    fallback = res.error_message.decode("utf-8", errors="replace").strip()
    raw_pos = _diag_text(res, ord("P"))
    pos_int = int(raw_pos) if raw_pos is not None and raw_pos.isdigit() else None
    return PgErrorFields(
        sqlstate=_diag_text(res, ord("C")) or "",
        message=_diag_text(res, ord("M")) or fallback,
        severity=_diag_text(res, ord("V")) or _diag_text(res, ord("S")),
        detail=_diag_text(res, ord("D")),
        hint=_diag_text(res, ord("H")),
        position=pos_int,
        schema_name=_diag_text(res, ord("s")),
        table_name=_diag_text(res, ord("t")),
        column_name=_diag_text(res, ord("c")),
        data_type_name=_diag_text(res, ord("d")),
        constraint_name=_diag_text(res, ord("n")),
        routine=_diag_text(res, ord("R")),
    )


def parse_describe_group(
    group: Sequence[Sequence[_RawPgResultProto]],
    *,
    fatal_status: int,
) -> RawDescribeOutcome:
    """Convert one per-statement pipeline result group into `RawDescribeOutcome`."""
    for res_list in group:
        for res in res_list:
            if res.status == fatal_status:
                return RawDescribeOutcome(error=_extract_result_error(res))
    desc = group[1][0]
    params = tuple(int(desc.param_type(i)) for i in range(desc.nparams))
    cols = tuple(
        (
            (desc.fname(i) or b"").decode("utf-8", errors="replace"),
            int(desc.ftype(i)),
            int(desc.ftable(i)),
            int(desc.ftablecol(i)),
            int(desc.fmod(i)),
        )
        for i in range(desc.nfields)
    )
    return RawDescribeOutcome(params=params, columns=cols)


def _enqueue_stmt_commands(
    pgconn: _RawPgConnProto,
    stmts: Sequence[tuple[str, tuple[int, ...]]],
) -> deque[Callable[[], None]]:
    commands: deque[Callable[[], None]] = deque()
    for sql, param_oids in stmts:
        sql_bytes = sql.encode("utf-8")
        oids_arg = list(param_oids) if param_oids else None
        commands.append(partial(pgconn.send_prepare, b"", sql_bytes, oids_arg))
        commands.append(partial(pgconn.send_describe_prepared, b""))
        commands.append(partial(pgconn.send_close_prepared, b""))
        commands.append(pgconn.pipeline_sync)
    return commands


def _drain_pipeline_results(
    pgconn: _RawPgConnProto,
    *,
    sync_status: int,
    groups: list[list[list[_RawPgResultProto]]],
    cur_group: list[list[_RawPgResultProto]],
    cur_res: list[_RawPgResultProto],
) -> None:
    while pgconn.notifies() is not None:
        pass
    while not pgconn.is_busy():
        res = pgconn.get_result()
        if res is None:
            if not cur_res:
                break
            cur_group.append(list(cur_res))
            cur_res.clear()
        elif res.status == sync_status:
            groups.append(list(cur_group))
            cur_group.clear()
        else:
            cur_res.append(res)


def _describe_pipeline_gen[W](
    pgconn: _RawPgConnProto,
    stmts: Sequence[tuple[str, tuple[int, ...]]],
    *,
    wait_rw: W,
    wait_r: W,
    ready_r: int,
    ready_w: int,
    sync_status: int,
) -> Generator[W, int, list[list[list[_RawPgResultProto]]]]:
    commands = _enqueue_stmt_commands(pgconn, stmts)
    target = len(stmts)
    groups: list[list[list[_RawPgResultProto]]] = []
    cur_group: list[list[_RawPgResultProto]] = []
    cur_res: list[_RawPgResultProto] = []
    needs_flush = True

    while len(groups) < target:
        wait_dir = wait_rw if (commands or needs_flush) else wait_r
        ready = yield wait_dir
        if ready & ready_r:
            pgconn.consume_input()
            _drain_pipeline_results(
                pgconn,
                sync_status=sync_status,
                groups=groups,
                cur_group=cur_group,
                cur_res=cur_res,
            )
        if ready & ready_w:
            if commands:
                commands.popleft()()
            needs_flush = pgconn.flush() == 1
    return groups


async def describe_wire_statements(
    conn: PgConnection,
    stmts: Sequence[tuple[str, tuple[int, ...]]],
) -> list[RawDescribeOutcome]:
    """Run zero-execution `Parse` + `Describe('S')` + `Close('S')` for 1..N statements in 1 RTT."""
    if not stmts:
        return []
    from psycopg import AsyncConnection, pq  # noqa: PLC0415 — lazy driver import
    from psycopg import Error as PsyError  # noqa: PLC0415
    from psycopg.waiting import Ready, Wait  # noqa: PLC0415

    raw_conn = conn._conn
    assert isinstance(raw_conn, AsyncConnection)
    pgconn = raw_conn.pgconn
    conn._in_flight = True
    try:
        pgconn.enter_pipeline_mode()
        gen = _describe_pipeline_gen(
            pgconn,
            stmts,
            wait_rw=Wait.RW,
            wait_r=Wait.R,
            ready_r=int(Ready.R),
            ready_w=int(Ready.W),
            sync_status=int(pq.ExecStatus.PIPELINE_SYNC),
        )
        groups = await raw_conn.wait(gen)
        pgconn.exit_pipeline_mode()
    except asyncio.CancelledError:
        conn.poisoned = True
        with contextlib.suppress(Exception):
            await raw_conn.cancel_safe(timeout=0.5)
        raise
    except PsyError as exc:
        conn.poisoned = True
        raise translate_wire_error(exc) from exc
    except BaseException:
        conn.poisoned = True
        raise
    finally:
        conn._in_flight = False
        conn.touch()
    fatal_status = int(pq.ExecStatus.FATAL_ERROR)
    return [parse_describe_group(g, fatal_status=fatal_status) for g in groups]


__all__ = [
    "DescribedColumn",
    "ParamDesc",
    "PreparedContractIssue",
    "PreparedVerifyReport",
    "QueryDescription",
    "RawDescribeOutcome",
    "describe_wire_statements",
    "parse_describe_group",
]
