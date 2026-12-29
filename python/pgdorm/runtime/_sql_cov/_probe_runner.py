"""Runtime shadow-probe preparation, saturation dispatch, and result recording."""

import sys
from collections.abc import Sequence
from pathlib import Path
from types import FrameType
from typing import Protocol, Self, runtime_checkable

from pgdorm.enums import SqlBranchKind
from pgdorm.model import Table, TableAlias, TableInfo, TypeTable, TypeTableAlias
from pgdorm.query import BoundQuery, Executable, PreparedQuery, Select, WithQuery, WriteWithQuery
from pgdorm.query._internal import (
    PreparedProbe,
    extract_coverage_cols,
    extract_unprobeable_ack_reason,
    table_not_null_cols,
    table_range_cols,
    target_table_of,
)
from pgdorm.runtime._sql_cov._recorder import (
    CoverageSchemaSpec,
    SqlCoverageRecorder,
    _is_plumbing_frame,
    _table_def_callsite,
    capture_callsite,
)
from pgdorm.runtime._sql_cov._report_model import SqlCallsite
from pgdorm.runtime._sql_cov._sql_cov import (
    _PAUSED,
    _SCOPED_RECORDERS,
    _STATE,
    _PendingExtras,
    _PendingProbe,
)
from pgdorm.runtime._sql_cov._sql_cov_schema import cols_for_tables


class _CompiledProbeTarget(Protocol):
    @property
    def sql(self) -> str: ...

    @property
    def op_tag(self) -> str | None: ...

    @property
    def shape_hash(self) -> int: ...

    def attach_coverage_probe(self, spec: object) -> tuple[Self, PreparedProbe]: ...


@runtime_checkable
class _HasDefCallsite(Protocol):
    _cov_def_callsite: object


@runtime_checkable
class _HasParamNames(Protocol):
    param_names: object


def _active_recorders() -> tuple[SqlCoverageRecorder, ...]:
    if _STATE.active <= 0 or _PAUSED.get() > 0:
        return ()
    scoped = _SCOPED_RECORDERS.get()
    session = _STATE.session
    seen: list[SqlCoverageRecorder] = []
    if isinstance(session, SqlCoverageRecorder):
        seen.append(session)
    for rec in scoped:
        if isinstance(rec, SqlCoverageRecorder) and rec not in seen:
            seen.append(rec)
    return tuple(seen)


def _match_schema_targets(
    recorders: Sequence[SqlCoverageRecorder],
    tbl_cls: type[object] | None,
    _verb: str | None,
) -> tuple[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]], ...]:
    if tbl_cls is None:
        return ()
    tbl_cs = _table_def_callsite(tbl_cls)
    if tbl_cs is None:
        return ()
    matched: list[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]]] = []
    for rec in recorders:
        if rec._matches_callsite(tbl_cs):
            matched.append((rec, (tbl_cs,)))
    return tuple(matched)


def _extract_def_callsite(stmt: Executable[object] | None) -> SqlCallsite | None:
    raw = stmt._cov_def_callsite if isinstance(stmt, _HasDefCallsite) else None
    if not isinstance(raw, tuple) or len(raw) != 3:
        return None
    file_path, lineno, fn = raw
    if isinstance(file_path, str) and isinstance(lineno, int) and isinstance(fn, str):
        resolved = Path(file_path).resolve()
        if _is_plumbing_frame(resolved):
            return None
        return SqlCallsite(file=str(resolved), line=lineno, function=fn, is_definition=True)
    return None


def _extract_param_names(stmt: Executable[object] | None) -> tuple[str, ...] | None:
    names = stmt.param_names if isinstance(stmt, _HasParamNames) else None
    if isinstance(names, (tuple, list)):
        return tuple(str(x) for x in names)
    return None


def _register_rollup_tables(
    rollup_tables: dict[str, type[object]], tables: Sequence[type[object]]
) -> None:
    for tbl in tables:
        meta = TableInfo.try_of(tbl)
        if meta is None or not meta.table:
            continue
        rollup_tables[meta.table] = tbl
        if meta.schema:
            rollup_tables[f"{meta.schema}.{meta.table}"] = tbl


def _is_shortcut_dml_call() -> bool:
    frame: FrameType | None = sys._getframe(1)
    steps = 0
    while frame is not None and steps < 16:
        fn = frame.f_code.co_name
        p = Path(frame.f_code.co_filename)
        if p.parent.name in ("_pool", "_exec") and fn in ("update", "delete"):
            return True
        frame = frame.f_back
        steps += 1
    return False


def _select_tables_of(stmt: Executable[object] | PreparedQuery[object]) -> list[type[object]]:
    cur: Executable[object] | PreparedQuery[object] = stmt
    if isinstance(cur, BoundQuery):
        cur = cur.prepared._stmt
    elif isinstance(cur, PreparedQuery):
        cur = cur._stmt
    if isinstance(cur, (WithQuery, WriteWithQuery)):
        cur = cur.query
    if not isinstance(cur, Select):
        return []
    out: list[type[object]] = []
    for item in (cur.source, *(j.target for j in cur.joins)):
        tbl: object = (
            item.__pg_meta__.table_cls if isinstance(item, (TableAlias, TypeTableAlias)) else item
        )
        if isinstance(tbl, type) and TableInfo.try_of(tbl) is not None:
            out.append(tbl)
    return out


def _build_schema_spec(
    stmt: Executable[object] | None,
    extra_tables: Sequence[type[Table | TypeTable]],
    safe_functions: Sequence[tuple[str, str]],
    *,
    strict: bool,
    shortcut_dml: bool = False,
) -> tuple[CoverageSchemaSpec, dict[str, type[object]]]:
    rollup_tables: dict[str, type[object]] = {}
    if stmt is not None:
        nn_cols, rc_cols = extract_coverage_cols(stmt)
        tgt = target_table_of(stmt)
        sel_tbls = _select_tables_of(stmt)
        _register_rollup_tables(
            rollup_tables,
            (*extra_tables, *sel_tbls, *((tgt,) if tgt is not None else ())),
        )
    else:
        nn_cols = cols_for_tables(extra_tables, table_not_null_cols)
        rc_cols = cols_for_tables(extra_tables, table_range_cols)
        _register_rollup_tables(rollup_tables, extra_tables)
    spec = CoverageSchemaSpec(
        not_null_cols=nn_cols,
        range_cols=rc_cols,
        safe_functions=tuple(safe_functions),
        strict=strict,
        shortcut_dml=shortcut_dml,
    )
    return spec, rollup_tables


def _resolve_primary_table(
    stmt: Executable[object] | None, extra_tables: Sequence[type[Table | TypeTable]]
) -> type[object] | None:
    if stmt is None:
        return extra_tables[0] if extra_tables else None
    tgt = target_table_of(stmt)
    if tgt is not None:
        return tgt
    sel_tbls = _select_tables_of(stmt)
    return sel_tbls[0] if sel_tbls else None


def _split_probe_targets(
    matched: Sequence[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]]],
    shape_hash: str,
) -> tuple[
    list[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]]],
    list[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]]],
]:
    need_probe: list[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]]] = []
    saturated: list[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]]] = []
    for rec, cs_tuple in matched:
        if rec._is_saturated(shape_hash):
            saturated.append((rec, cs_tuple))
        else:
            need_probe.append((rec, cs_tuple))
    return need_probe, saturated


def prepare_query_probe[C: _CompiledProbeTarget](
    stmt: Executable[object] | None,
    compiled: C,
    *,
    extra_tables: Sequence[type[Table | TypeTable]] = (),
    safe_functions: Sequence[tuple[str, str]] = (),
) -> tuple[C, _PendingProbe | None]:
    recorders = _active_recorders()
    if not recorders:
        return compiled, None

    call_cs = capture_callsite()
    def_cs = _extract_def_callsite(stmt)
    matched = [
        (rec, cs_tuple)
        for rec in recorders
        if (cs_tuple := rec._match_callsites(call_cs, def_cs)) is not None
    ]
    tbl_cls = _resolve_primary_table(stmt, extra_tables)
    shape_hash = f"{compiled.shape_hash:016x}"
    if not matched:
        if _match_schema_targets(recorders, tbl_cls, None):
            return compiled, _PendingProbe(
                probe=None,
                shape_hash=shape_hash,
                sql=compiled.sql,
                op_tag=compiled.op_tag,
                targets=(),
                extras=_PendingExtras(table_cls=tbl_cls),
            )
        return compiled, None

    need_probe, saturated = _split_probe_targets(matched, shape_hash)

    ack_reason = extract_unprobeable_ack_reason(stmt)
    param_names = _extract_param_names(stmt)

    if not need_probe:
        return compiled, _PendingProbe(
            probe=None,
            shape_hash=shape_hash,
            sql=compiled.sql,
            op_tag=compiled.op_tag,
            targets=(),
            unprobeable_ack_reason=ack_reason,
            extras=_PendingExtras(
                saturated_targets=tuple(saturated),
                param_names=param_names,
                def_callsite=def_cs,
                table_cls=tbl_cls,
            ),
        )

    use_strict = any(rec._strict for rec, _ in need_probe)
    spec, rollup_tables = _build_schema_spec(
        stmt,
        extra_tables,
        safe_functions,
        strict=use_strict,
        shortcut_dml=_is_shortcut_dml_call(),
    )
    probed_compiled, probe = compiled.attach_coverage_probe(spec)
    pending = _PendingProbe(
        probe=probe,
        shape_hash=shape_hash,
        sql=compiled.sql,
        op_tag=compiled.op_tag,
        targets=tuple(need_probe),
        unprobeable_ack_reason=ack_reason,
        extras=_PendingExtras(
            saturated_targets=tuple(saturated),
            param_names=param_names,
            def_callsite=def_cs,
            table_cls=tbl_cls,
            rollup_tables=rollup_tables,
        ),
    )
    return probed_compiled, pending


def _dml_match_hit(outcome: str, rows_affected: int | None) -> bool:
    if rows_affected is None:
        return False
    if outcome in ("non_zero_rows", "matched"):
        return rows_affected > 0
    if outcome in ("zero_rows", "conflict"):
        return rows_affected == 0
    return False


def _merge_dml_result_hits(
    probe: PreparedProbe,
    probe_hits: Sequence[bool] | None,
    rows_affected: int | None,
) -> list[bool] | None:
    branches = sorted(probe.branches, key=lambda b: b.index)
    if not branches:
        return []
    out: list[bool] = [False] * len(branches)
    p_idx = 0
    for idx, b in enumerate(branches):
        kind = SqlBranchKind(b.kind) if not isinstance(b.kind, SqlBranchKind) else b.kind
        if kind in (SqlBranchKind.DML_MATCH, SqlBranchKind.OPTIMISTIC_LOCK):
            out[idx] = _dml_match_hit(str(b.outcome), rows_affected)
        else:
            out[idx] = (
                bool(probe_hits[p_idx])
                if probe_hits is not None and p_idx < len(probe_hits)
                else False
            )
            p_idx += 1
    return out


def _dispatch_saturated(pending: _PendingProbe) -> None:
    for rec, cs in pending.saturated_targets:
        rec._record_saturated_exec(pending, cs)


def finish_probe(
    pending: _PendingProbe | None,
    *,
    hits: Sequence[bool] | None = None,
    rows_affected: int | None = None,
    probe_error: str | None = None,
    exec_error: object = None,
) -> None:
    if pending is None or pending.completed:
        return
    pending.completed = True
    _dispatch_saturated(pending)
    if not pending.targets:
        return
    probe = pending.probe
    if (
        exec_error is not None
        and probe is not None
        and (probe.probe_timing != "before_main" or hits is None)
    ):
        return
    merged_hits = (
        _merge_dml_result_hits(probe, hits, rows_affected)
        if probe is not None and probe.unprobeable_reason is None
        else None
    )
    for rec, cs in pending.targets:
        rec._record_probe(pending, cs, merged_hits, probe_error)


def finish_probe_if_completed(
    pending: _PendingProbe | None,
    *,
    hits: Sequence[bool] | None = None,
    rows_affected: int | None = None,
    probe_error: str | None = None,
) -> None:
    if pending is None or pending.completed:
        return
    if pending.probe is None and not pending.saturated_targets and hits is None:
        return
    finish_probe(pending, hits=hits, rows_affected=rows_affected, probe_error=probe_error)


__all__ = [
    "_active_recorders",
    "_match_schema_targets",
    "finish_probe",
    "finish_probe_if_completed",
    "prepare_query_probe",
]
