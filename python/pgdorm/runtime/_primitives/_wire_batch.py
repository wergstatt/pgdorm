"""Batch response helpers, prepared entry metadata, and PgWireError for PgConnection."""

from dataclasses import dataclass

from pgdorm.runtime._primitives import _wire_proto as wp
from pgdorm.runtime._primitives._wire_types import (
    ColumnDesc,
    ExecutedStmtInfo,
    PgErrorFields,
    WireStmt,
    WireStmtResult,
    parse_command_tag_rows,
    parse_error_fields,
)


class PreparedEntry:
    __slots__ = ("columns", "name")

    def __init__(self, name: str, columns: tuple[ColumnDesc, ...] | None = None) -> None:
        self.name = name
        self.columns = columns


@dataclass(frozen=True, kw_only=True, slots=True)
class PgConnOptions:
    password: str
    oauth_token: str | None = None
    application_name: str | None = None
    search_path_option: str | None = None
    startup_timeout_options: str | None = None
    prepared_statements: bool = True
    prepare_threshold: int = 1
    stmt_cache_capacity: int = 256


@dataclass(frozen=True, kw_only=True, slots=True)
class BatchFlushSummary:
    sync_count: int
    bytes_sent: int
    bytes_recv: int
    wall_us: int
    statements: tuple[ExecutedStmtInfo, ...]
    error_sqlstate: str | None = None
    error_message: str | None = None


class PgWireError(RuntimeError):
    """Structured error raised by PgConnection carrying PG error fields and statement context."""

    def __init__(
        self,
        fields: PgErrorFields,
        *,
        stmt_index: int | None = None,
        sql: str | None = None,
        op_tag: str | None = None,
    ) -> None:
        super().__init__(fields.message)
        self.fields = fields
        self.stmt_index = stmt_index
        self.sql = sql
        self.op_tag = op_tag


def store_prepared_cols(entry: PreparedEntry | None, cols: tuple[ColumnDesc, ...]) -> None:
    if entry is not None and entry.columns is None:
        entry.columns = cols


def step_batch_msg(
    tag: int,
    payload: bytes,
    entry: PreparedEntry | None,
    cur_cols: tuple[ColumnDesc, ...],
) -> tuple[tuple[ColumnDesc, ...], bool]:
    if tag == wp.TAG_ROW_DESCRIPTION:
        cols = wp.parse_row_description(payload)
        store_prepared_cols(entry, cols)
        return cols, False
    if tag == wp.TAG_NO_DATA:
        store_prepared_cols(entry, ())
        return (), False
    return cur_cols, tag in (wp.TAG_COMMAND_COMPLETE, wp.TAG_EMPTY_QUERY)


class BatchReader:
    """Zero-coroutine batch frame accumulator for PgConnection.execute_batch."""

    __slots__ = (
        "cur_cols",
        "cur_rows",
        "first_err",
        "idx",
        "planned",
        "results",
        "stmt_offset",
        "stmts",
    )

    def __init__(
        self,
        stmts: list[WireStmt],
        planned: list[tuple[PreparedEntry | None, bool, bool]],
        stmt_offset: int,
    ) -> None:
        self.stmts = stmts
        self.planned = planned
        self.stmt_offset = stmt_offset
        self.results: list[WireStmtResult] = []
        self.idx = 0
        self.cur_cols: tuple[ColumnDesc, ...] = ()
        self.cur_rows: list[bytes] = []
        self.first_err: PgWireError | None = None

    def feed(self, frames: list[tuple[int, bytes]]) -> bool:
        """Consume buffered wire frames; return True once ReadyForQuery is processed."""
        tag_row = wp.TAG_DATA_ROW
        tag_rfq = wp.TAG_READY_FOR_QUERY
        tag_err = wp.TAG_ERROR
        n_stmts = len(self.stmts)
        for tag, payload in frames:
            if tag == tag_rfq:
                return True
            if tag == tag_err:
                if self.first_err is None:
                    self.first_err = build_stmt_error(
                        self.stmts, self.idx, payload, stmt_offset=self.stmt_offset
                    )
                continue
            if self.first_err is not None or self.idx >= n_stmts:
                continue
            if tag == tag_row:
                self.cur_rows.append(payload)
                continue
            self._step_non_row(tag, payload)
        return False

    def _step_non_row(self, tag: int, payload: bytes) -> None:
        idx = self.idx
        self.cur_cols, done = step_batch_msg(tag, payload, self.planned[idx][0], self.cur_cols)
        if done:
            self.results.append(
                finish_stmt_result(
                    self.stmts[idx], self.planned[idx], self.cur_cols, self.cur_rows, tag, payload
                )
            )
            self.idx = idx + 1
            self.cur_cols = ()
            self.cur_rows = []


def build_stmt_error(
    stmts: list[WireStmt],
    idx: int,
    payload: bytes,
    *,
    stmt_offset: int = 0,
) -> PgWireError:
    fields = parse_error_fields(payload)
    err_idx = idx if idx < len(stmts) else max(0, len(stmts) - 1)
    err_stmt = stmts[err_idx]
    if err_stmt.silent or err_stmt.sql.strip().upper() == "COMMIT":
        adj_idx: int | None = None
    else:
        non_silent_idx = sum(1 for s in stmts[:err_idx] if not s.silent)
        adj_idx = max(0, non_silent_idx - stmt_offset)
    return PgWireError(
        fields,
        stmt_index=adj_idx,
        sql=err_stmt.sql,
        op_tag=err_stmt.op_tag,
    )


def finish_stmt_result(
    stmt: WireStmt,
    plan: tuple[PreparedEntry | None, bool, bool],
    cur_cols: tuple[ColumnDesc, ...],
    cur_rows: list[bytes],
    tag: int,
    payload: bytes,
) -> WireStmtResult:
    cmd = (
        payload.rstrip(b"\x00").decode("utf-8", errors="replace")
        if tag == wp.TAG_COMMAND_COMPLETE
        else ""
    )
    entry, hit, _ = plan
    cols = cur_cols or (entry.columns if entry and entry.columns else ())
    return WireStmtResult(
        columns=cols,
        raw_rows=cur_rows,
        rows_affected=parse_command_tag_rows(cmd),
        command_tag=cmd,
        prepared_hit=hit,
        sql=stmt.sql,
        op_tag=stmt.op_tag,
    )


def build_exec_infos(
    stmts: list[WireStmt],
    planned: list[tuple[PreparedEntry | None, bool, bool]],
    results: list[WireStmtResult],
) -> tuple[ExecutedStmtInfo, ...]:
    return tuple(
        ExecutedStmtInfo(
            sql=s.sql,
            op_tag=s.op_tag,
            shape_hash=s.shape_hash or 0,
            prepared_hit=hit,
            rows=len(results[i].raw_rows) if i < len(results) else 0,
            rows_affected=results[i].rows_affected if i < len(results) else 0,
        )
        for i, (s, (_, hit, _)) in enumerate(zip(stmts, planned, strict=True))
        if not s.silent
    )
