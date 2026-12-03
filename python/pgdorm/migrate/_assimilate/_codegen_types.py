import keyword
import re
from collections.abc import Sequence

from pgdorm.migrate._assimilate._adoption import (
    AdoptionMap,
    TableMapping,
    is_legacy_uuid_default,
)
from pgdorm.migrate._catalog import ColumnSnapshot, TableSnapshot, normalize_pg_type
from pgdorm.migrate.enums import PkStrategy, SurrogatePkType

_VARCHAR_RE = re.compile(r"^character varying\((\d+)\)$")
_CHAR_RE = re.compile(r"^character\((\d+)\)$")
_NUMERIC_RE = re.compile(r"^numeric\((\d+)(?:,(\d+))?\)$")
_INTERVAL_RE = re.compile(r"^interval(?:\s+[a-z]+(?:\s+to\s+[a-z]+)?)?(?:\s*\(\d+\))?$")
_STR_LIT_RE = re.compile(r"^'((?:[^']|'')*)'(?:::[a-zA-Z0-9_.\"\s\[\]()]+)?$")
_INT_LIT_RE = re.compile(r"^\(?(-?\d+)\)?(?:::[a-zA-Z0-9_.\s]+)?$")
_FLOAT_LIT_RE = re.compile(r"^\(?(-?\d+\.\d+)\)?(?:::[a-zA-Z0-9_.\s]+)?$")
_NON_IDENT_RE = re.compile(r"[^a-zA-Z0-9_]+")

_SCALAR_TYPE_MAP: frozendict[str, tuple[str, tuple[str, ...]]] = frozendict(
    {
        "bigint": ("int", ()),
        "integer": ("pg.Int4", ()),
        "smallint": ("pg.Int2", ()),
        "real": ("pg.Float4", ()),
        "double precision": ("float", ()),
        "boolean": ("bool", ()),
        "text": ("str", ()),
        "character varying": ("str", ()),
        "bytea": ("bytes", ()),
        "uuid": ("UUID", ("from uuid import UUID",)),
        "date": ("date", ("from datetime import date",)),
        "time without time zone": ("time", ("from datetime import time",)),
        "timestamp with time zone": ("datetime", ("from datetime import datetime",)),
        "timestamp without time zone": ("pg.Timestamp", ()),
        "interval": ("timedelta", ("from datetime import timedelta",)),
        "numeric": ("Decimal", ("from decimal import Decimal",)),
        "json": ("pg.Json[pg.JsonValue]", ()),
        "jsonb": ("pg.Jsonb[pg.JsonValue]", ()),
        "inet": ("IPv4Address", ("from ipaddress import IPv4Address",)),
        "cidr": ("IPv4Address", ("from ipaddress import IPv4Address",)),
        "int4range": ("pg.Range[int]", ()),
        "int8range": ("pg.Range[int]", ()),
        "daterange": ("pg.Range[date]", ("from datetime import date",)),
        "tstzrange": ("pg.Range[datetime]", ("from datetime import datetime",)),
    }
)

SERVER_MANAGED_DEFAULT = "__server_managed__"

_SIMPLE_DEFAULTS: frozendict[str, str] = frozendict(
    {
        "now()": "pg.now()",
        "current_timestamp": "pg.now()",
        "current_date": "pg.current_date()",
        "uuidv7()": "pg.uuidv7()",
        "gen_random_uuid()": "pg.uuidv4()",
        "true": "True",
        "false": "False",
    }
)


def _enum_member_name(raw_code: str, used: set[str]) -> str:
    cleaned = _NON_IDENT_RE.sub("_", raw_code.strip()).strip("_").upper()
    if not cleaned or cleaned[0].isdigit() or keyword.iskeyword(cleaned.lower()):
        cleaned = f"V_{cleaned}" if cleaned else "V_EMPTY"
    cand = cleaned
    n = 2
    while cand in used:
        cand = f"{cleaned}_{n}"
        n += 1
    used.add(cand)
    return cand


def map_pg_type(
    pg_type: str,
    imports: set[str],
    warnings: list[str],
    col_label: str,
    *,
    bind_mode: bool = False,
) -> str:
    norm = normalize_pg_type(pg_type)
    if norm.endswith("[]"):
        inner = map_pg_type(norm[:-2], imports, warnings, col_label, bind_mode=bind_mode)
        return f"list[{inner}]"
    if bind_mode and norm == "character varying":
        imports.add("from typing import Annotated")
        return "Annotated[str, pg.CustomType(pg_type='character varying')]"
    if norm in _SCALAR_TYPE_MAP:
        py_ty, req_imports = _SCALAR_TYPE_MAP[norm]
        imports.update(req_imports)
        return py_ty
    if _INTERVAL_RE.match(norm):
        imports.add("from datetime import timedelta")
        return "timedelta"
    return _map_parametric_or_custom_type(norm, pg_type, imports, warnings, col_label)


def map_col_type_and_mods(
    pg_type: str,
    imports: set[str],
    warnings: list[str],
    col_label: str,
    *,
    bind_mode: bool = False,
    allow_inline_mods: bool = True,
) -> tuple[str, tuple[str, ...]]:
    """Map a PG column type, extracting `max_len`/`precision`/`scale` kwargs when inlinable."""
    if allow_inline_mods:
        norm = normalize_pg_type(pg_type)
        if m := _VARCHAR_RE.match(norm):
            return "str", (f"max_len={m.group(1)}",)
        if m := _NUMERIC_RE.match(norm):
            imports.add("from decimal import Decimal")
            scale = m.group(2)
            mods = (
                (f"precision={m.group(1)}", f"scale={scale}")
                if scale and scale != "0"
                else (f"precision={m.group(1)}",)
            )
            return "Decimal", mods
    return map_pg_type(pg_type, imports, warnings, col_label, bind_mode=bind_mode), ()


def _map_parametric_or_custom_type(
    norm: str,
    raw_pg_type: str,
    imports: set[str],
    warnings: list[str],
    col_label: str,
) -> str:
    imports.add("from typing import Annotated")
    if m := _VARCHAR_RE.match(norm):
        return f"Annotated[str, pg.MaxLen({m.group(1)})]"
    if m := _CHAR_RE.match(norm):
        return f"Annotated[str, pg.CustomType(pg_type='character({m.group(1)})')]"
    if m := _NUMERIC_RE.match(norm):
        imports.add("from decimal import Decimal")
        scale = m.group(2)
        if scale and scale != "0":
            return f"Annotated[Decimal, pg.Numeric({m.group(1)}, {scale})]"
        return f"Annotated[Decimal, pg.Numeric({m.group(1)})]"
    warnings.append(
        f"Column {col_label} uses custom/unmapped PostgreSQL type {raw_pg_type!r}; "
        "emitted Annotated[str, pg.CustomType(...)]."
    )
    return f"Annotated[str, pg.CustomType(pg_type={norm!r})]"


def _render_literal_default(raw: str, pg_type: str, imports: set[str]) -> str:
    norm_ty = normalize_pg_type(pg_type)
    if m := _INT_LIT_RE.match(raw):
        return str(int(m.group(1)))
    if m := _FLOAT_LIT_RE.match(raw):
        if norm_ty.startswith("numeric"):
            imports.add("from decimal import Decimal")
            return f"Decimal({m.group(1)!r})"
        return repr(float(m.group(1)))
    if m := _STR_LIT_RE.match(raw):
        unescaped = m.group(1).replace("''", "'")
        if norm_ty in ("json", "jsonb") and unescaped == "{}":
            return "{}"
        if norm_ty in ("json", "jsonb") and unescaped == "[]":
            return "[]"
        if norm_ty.endswith("[]") and unescaped == "{}":
            return "[]"
        return repr(unescaped)
    return SERVER_MANAGED_DEFAULT


def render_default_arg(
    col: ColumnSnapshot,
    *,
    migrate_serial_to_identity: bool,
    migrate_uuid_to_uuidv7: bool = False,
    is_type_table: bool = False,
    imports: set[str],
) -> str | None:
    if is_type_table and col.primary_key:
        return None
    if col.identity:
        return "pg.identity()"
    if col.default_sql is None:
        return None
    raw = col.default_sql.strip()
    low = raw.lower()
    if migrate_serial_to_identity and col.primary_key and low.startswith("nextval("):
        return "pg.identity()"
    if migrate_uuid_to_uuidv7 and col.primary_key and is_legacy_uuid_default(raw):
        return "pg.uuidv7()"
    if simple := _SIMPLE_DEFAULTS.get(low):
        return simple
    if col.primary_key:
        return SERVER_MANAGED_DEFAULT
    return _render_literal_default(raw, col.pg_type, imports)


def _render_enum_members(
    rows: Sequence[tuple[str, str]],
    *,
    is_uuid: bool,
    cls_name: str,
    src_name: str,
    warnings: list[str],
) -> tuple[list[str], list[tuple[str, str]]]:
    if not rows:
        warnings.append(
            f"TypeTable {cls_name!r} (from {src_name!r}) has no seeded rows; "
            "emitted placeholder enum member UNKNOWN."
        )
        placeholder = (
            '    UNKNOWN = UUID("00000000-0000-0000-0000-000000000000")'
            if is_uuid
            else "    UNKNOWN = 0"
        )
        return [placeholder], []

    lines: list[str] = []
    custom_codes: list[tuple[str, str]] = []
    used: set[str] = set()
    for pk_val, code_val in rows:
        member = _enum_member_name(code_val, used)
        val_expr = f"UUID({pk_val!r})" if is_uuid else str(int(pk_val))
        lines.append(f"    {member} = {val_expr}")
        if code_val != member.lower():
            custom_codes.append((member, code_val))
    return lines, custom_codes


def render_type_table_enum(
    cls_name: str,
    pk_pg_type: str,
    rows: Sequence[tuple[str, str]],
    imports: set[str],
    warnings: list[str],
    src_name: str,
) -> tuple[str, str, str | None, str]:
    """Return `(enum_cls_name, enum_code_block, codes_kwarg, pk_py_type)`."""
    enum_cls = f"{cls_name.removesuffix('Type')}Kind"
    norm_pk = normalize_pg_type(pk_pg_type)
    is_uuid = norm_pk == "uuid"
    if is_uuid:
        imports.update(("from enum import Enum", "from uuid import UUID"))
        enum_base, pk_py = "Enum", "UUID"
    else:
        imports.add("from enum import IntEnum")
        enum_base = "IntEnum"
        pk_py = {"smallint": "pg.Int2", "bigint": "pg.BigInt"}.get(norm_pk, enum_cls)

    member_lines, custom_codes = _render_enum_members(
        rows, is_uuid=is_uuid, cls_name=cls_name, src_name=src_name, warnings=warnings
    )
    code_block = "\n".join([f"class {enum_cls}({enum_base}):", *member_lines])
    codes_arg = (
        f"codes={{{', '.join(f'{enum_cls}.{m}: {c!r}' for m, c in custom_codes)}}}"
        if custom_codes
        else None
    )
    return enum_cls, code_block, codes_arg, pk_py


def _format_table_mapping(m: TableMapping) -> str:
    parts = [f"target={m.target!r}"]
    if m.columns:
        cols_s = ", ".join(f"{k!r}: {v!r}" for k, v in sorted(m.columns.items()))
        parts.append(f"columns={{{cols_s}}}")
    if m.as_type_table:
        parts.append("as_type_table=True")
    if m.pk_strategy is not PkStrategy.KEEP:
        parts.append(f"pk_strategy=pgm.enums.PkStrategy.{m.pk_strategy.name}")
    if m.migrate_serial_to_identity:
        parts.append("migrate_serial_to_identity=True")
    if m.migrate_uuid_to_uuidv7:
        parts.append("migrate_uuid_to_uuidv7=True")
    if m.surrogate_pk is not SurrogatePkType.BIGINT:
        parts.append(f"surrogate_pk=pgm.enums.SurrogatePkType.{m.surrogate_pk.name}")
    return f"pgm.TableMapping({', '.join(parts)})"


def render_adoption_map(adoption: AdoptionMap) -> str:
    lines = ["ADOPTION_MAP = pgm.AdoptionMap("]
    if adoption.tables:
        lines.append("    tables={")
        for src in sorted(adoption.tables):
            lines.append(f"        {src!r}: {_format_table_mapping(adoption.tables[src])},")
        lines.append("    },")
    if adoption.ignore_tables:
        ign = ", ".join(repr(t) for t in sorted(adoption.ignore_tables))
        lines.append(f"    ignore_tables=frozenset({{{ign}}}),")
    if adoption.enum_types:
        lines.append("    enum_types={")
        for ename, labels in sorted(adoption.enum_types.items()):
            lines.append(f"        {ename!r}: {tuple(labels)!r},")
        lines.append("    },")
    lines.append(")")
    return "\n".join(lines)


def needs_strict_pk_off(tbl: TableSnapshot, *, is_type_table: bool) -> bool:
    if is_type_table:
        return False
    if tbl.name.endswith("_type") or tbl.name == "type":
        return True
    if any(tc.is_primary_key for tc in tbl.temporal_constraints):
        return False
    pk_cols = tbl.pk_columns()
    expected_pk = f"{tbl.name}_id"
    if tbl.partition_by is not None:
        return set(pk_cols) != {expected_pk, *tbl.partition_by.columns}
    return pk_cols != (expected_pk,)
