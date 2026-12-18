import re
from collections.abc import Sequence
from datetime import UTC, datetime
from enum import Enum
from functools import lru_cache, singledispatch
from typing import Any, Protocol
from uuid import UUID

from pgdorm.typing import ExplainPlan, PgValue, Range, Table, Trace

type _SnapshotAtom = Table | Trace | ExplainPlan | PgValue
type SnapshotValue = _SnapshotAtom | Sequence[SnapshotValue]


class _TestLocationProto(Protocol):
    @property
    def snapshot_name(self) -> str: ...


class _SnapshotExtensionProto(Protocol):
    def __init__(self) -> None: ...
    @classmethod
    def get_snapshot_name(
        cls, *, test_location: _TestLocationProto, index: int | str = 0
    ) -> str: ...
    def serialize(
        self,
        data: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize accepts any value
        **kwargs: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize kwargs
    ) -> str: ...


_DEFAULT_SCHEMA_PATTERN = r"t_[0-9a-f]{12}"
_SCHEMA_QUAL_RE = re.compile(rf'"?(?:{_DEFAULT_SCHEMA_PATTERN})"?\.')
_SCHEMA_NAME_RE = re.compile(rf'"?\b(?:{_DEFAULT_SCHEMA_PATTERN})\b"?')
_PG_PARAM_SUFFIX_RE = re.compile(r"\[pg\d+\]")
_SNAPSHOT_TYPES = (Table, Trace, ExplainPlan, Range, UUID, datetime, tuple)
_SNAPSHOT_LIST_ELEMS = (Table, ExplainPlan, Range, tuple)


@lru_cache(maxsize=32)
def _compiled_schema_res(extra: tuple[str, ...]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    joined = "|".join((_DEFAULT_SCHEMA_PATTERN, *extra))
    return (
        re.compile(rf'"?(?:{joined})"?\.'),
        re.compile(rf'"?\b(?:{joined})\b"?'),
    )


def normalize_sql_for_docs(
    sql: str,
    *,
    extra_schema_patterns: Sequence[str] = (),
) -> str:
    """Strip ephemeral per-test schema prefixes (`\"t_<hex>\".`) and name bare ones `<schema>`."""
    if not extra_schema_patterns:
        return _SCHEMA_NAME_RE.sub("<schema>", _SCHEMA_QUAL_RE.sub("", sql))
    qual_re, name_re = _compiled_schema_res(tuple(extra_schema_patterns))
    return name_re.sub("<schema>", qual_re.sub("", sql))


def _format_type_name(val: SnapshotValue) -> str:
    match val:
        case list() if not val:
            return "list"
        case list():
            elem_types = sorted({type(x).__name__ for x in val})
            return f"list[{' | '.join(elem_types)}]"
        case _:
            return type(val).__name__


@singledispatch
def _format_value(val: SnapshotValue, _indent: int = 0) -> str:
    return repr(val)


@_format_value.register(Table)
def _(val: Table, indent: int = 0) -> str:
    pad, inner = " " * indent, " " * (indent + 2)
    cls = type(val)
    body = [
        f"{inner}{n}: {_format_type_name(v := getattr(val, cls.__pg_columns__[n].slot_name))} "
        f"= {_format_value(v, indent + 2)},"
        for n in cls.__pg_column_order__
    ]
    return "\n".join([f"{cls.__name__}(", *body, f"{pad})"])


@_format_value.register(Range)
def _(val: Range[PgValue], indent: int = 0) -> str:
    if val.empty:
        return "Range(empty)"
    lb, ub = "[" if val.lower_inc else "(", "]" if val.upper_inc else ")"
    return f"Range({lb}{_format_value(val.lower, indent)}, {_format_value(val.upper, indent)}{ub})"


@_format_value.register(Enum)
def _(val: Enum, _indent: int = 0) -> str:
    return f"{type(val).__name__}.{val.name}"


@_format_value.register(UUID)
def _(val: UUID, _indent: int = 0) -> str:
    return f"<UUID(v{val.version})>"


@_format_value.register(datetime)
def _(val: datetime, _indent: int = 0) -> str:
    if val.tzinfo is None:
        return "<datetime(naive)>"
    return f"<datetime({'UTC' if val.tzinfo == UTC else val.tzinfo})>"


@_format_value.register(ExplainPlan)
def _(val: ExplainPlan, indent: int = 0) -> str:
    pad, inner = " " * indent, " " * (indent + 2)
    sql_lines = "\n".join(
        f"{inner}  {ln}" if ln else "" for ln in normalize_sql_for_docs(val.sql).splitlines()
    )
    tree_lines = "\n".join(f"{inner}  {ln}" for ln in val.format_structure().splitlines())
    return f"ExplainPlan(\n{inner}sql:\n{sql_lines}\n{inner}plan:\n{tree_lines}\n{pad})"


@_format_value.register(Trace)
def _(val: Trace, indent: int = 0) -> str:
    pad, inner = " " * indent, " " * (indent + 2)
    lines = [f"Trace(rtts={val.rtts}, statements={val.statement_count}, flushes=["]
    for ev in val.events:
        lines.append(f"{inner}Wave(sync={ev.sync_count}, sql=[")
        for st in ev.statements:
            indented = "\n".join(
                f"{inner}    {ln}" if ln else ""
                for ln in normalize_sql_for_docs(st.sql).splitlines()
            )
            lines.extend((f"{inner}  ---", indented))
        lines.append(f"{inner}]),")
    lines.append(f"{pad}])")
    return "\n".join(lines)


@_format_value.register(list)
def _(val: list[SnapshotValue], indent: int = 0) -> str:
    if not val:
        return "[]"
    if isinstance(val[0], Table):
        pad, inner = " " * indent, " " * (indent + 2)
        return "\n".join(
            ["[", *(f"{inner}{_format_value(x, indent + 2)}," for x in val), f"{pad}]"]
        )
    return "[" + ", ".join(_format_value(x, indent) for x in val) + "]"


@_format_value.register(tuple)
def _(val: tuple[SnapshotValue, ...], indent: int = 0) -> str:
    return "(" + ", ".join(_format_value(x, indent) for x in val) + ")"


def make_syrupy_extension() -> type[_SnapshotExtensionProto]:
    """Build a `syrupy` `AmberSnapshotExtension` tailored for typed `pgdorm` models & traces."""
    try:
        from syrupy.extensions.amber import (  # noqa: PLC0415 — optional [testing] extra
            AmberSnapshotExtension,
        )
    except ModuleNotFoundError as exc:
        raise ImportError(
            "`make_syrupy_extension()` requires `syrupy`. "
            'Install optional testing dependencies: uv add --dev "pgdorm[testing]"'
        ) from exc

    class PgdormSnapshotExtension(AmberSnapshotExtension):
        @classmethod
        def get_snapshot_name(
            cls, *, test_location: _TestLocationProto, index: int | str = 0
        ) -> str:
            base = _PG_PARAM_SUFFIX_RE.sub("", str(test_location.snapshot_name))
            match index:
                case str():
                    return f"{base}[{index}]"
                case _ if index:
                    return f"{base}.{index}"
                case _:
                    return base

        def serialize(
            self,
            data: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize override
            **kwargs: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize override
        ) -> str:
            if isinstance(data, _SNAPSHOT_TYPES) or (
                isinstance(data, list) and bool(data) and isinstance(data[0], _SNAPSHOT_LIST_ELEMS)
            ):
                return _format_value(data)
            return super().serialize(data, **kwargs)

    return PgdormSnapshotExtension
