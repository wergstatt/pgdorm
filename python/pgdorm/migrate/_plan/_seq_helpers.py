import re
from collections.abc import Sequence
from typing import Literal

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import ColumnSnapshot

type _SeqDataType = Literal["smallint", "integer", "bigint"]

_NEXTVAL_RE = re.compile(
    r"^\s*nextval\(\s*'((?:[^']|'')+)'(?:::regclass)?\s*\)\s*$",
    re.IGNORECASE,
)
_IDENT_PART_RE = re.compile(r'"((?:[^"]|"")+)"|([^".\s]+)')
_SEQ_DATA_TYPES: frozendict[str, _SeqDataType] = frozendict(
    {
        "smallint": "smallint",
        "int2": "smallint",
        "integer": "integer",
        "int4": "integer",
        "int": "integer",
    }
)


def _split_regclass_ident(raw: str) -> tuple[str | None, str] | None:
    parts: list[str] = []
    pos = 0
    while pos < len(raw):
        match = _IDENT_PART_RE.match(raw, pos)
        if match is None:
            return None
        quoted, unquoted = match.groups()
        parts.append(quoted.replace('""', '"') if quoted is not None else unquoted)
        pos = match.end()
        if pos < len(raw):
            if raw[pos] != ".":
                return None
            pos += 1
    if len(parts) == 1:
        return (None, parts[0])
    if len(parts) == 2:
        return (parts[0], parts[1])
    return None


def parse_nextval_sequence(default_sql: str | None) -> tuple[str | None, str] | None:
    if default_sql is None:
        return None
    match = _NEXTVAL_RE.match(default_sql)
    if match is None:
        return None
    inner = match.group(1).replace("''", "'").strip()
    return _split_regclass_ident(inner)


def sequence_data_type(pg_type: str) -> _SeqDataType:
    return _SEQ_DATA_TYPES.get(pg_type.strip().lower(), "bigint")


def sequence_ddls_for_columns(
    columns: Sequence[ColumnSnapshot],
    *,
    table_schema: str,
    table_name: str,
) -> tuple[list[RustCompiledDdl], list[RustCompiledDdl]]:
    before: list[RustCompiledDdl] = []
    after: list[RustCompiledDdl] = []
    for col in columns:
        parsed = parse_nextval_sequence(col.default_sql)
        if parsed is None:
            continue
        parsed_schema, seq_name = parsed
        seq_schema = parsed_schema or table_schema
        before.append(
            RustCompiledDdl.create_sequence(
                seq_schema,
                seq_name,
                data_type=sequence_data_type(col.pg_type),
                if_not_exists=True,
            )
        )
        after.append(
            RustCompiledDdl.alter_sequence_owned_by(
                seq_schema,
                seq_name,
                table_schema,
                table_name,
                col.name,
            )
        )
    return before, after
