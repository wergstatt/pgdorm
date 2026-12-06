import keyword
import re
from collections.abc import Sequence

from pgdorm.migrate._assimilate._adoption import (
    AdoptionMap,
    TableMapping,
    is_legacy_uuid_default,
)
from pgdorm.migrate._catalog import ColumnSnapshot, normalize_pg_type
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
        "tsvector": ("pg.TsVector", ()),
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
) -> str:
    norm = normalize_pg_type(pg_type)
    if norm.endswith("[]"):
        inner = map_pg_type(norm[:-2], imports, warnings, col_label)
        return f"list[{inner}]"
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
    return map_pg_type(pg_type, imports, warnings, col_label), ()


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


_INT_TYPES: frozenset[str] = frozenset({"smallint", "integer", "bigint"})
_FLOAT_TYPES: frozenset[str] = frozenset({"real", "double precision"})
_SIGNED_INT_RE = re.compile(r"^-?\d+$")
_SIGNED_DEC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _render_str_literal_default(unescaped: str, norm_ty: str, imports: set[str]) -> str:
    if norm_ty in _INT_TYPES and _SIGNED_INT_RE.match(unescaped):
        return str(int(unescaped))
    if norm_ty.startswith("numeric") and _SIGNED_DEC_RE.match(unescaped):
        imports.add("from decimal import Decimal")
        return f"Decimal({unescaped!r})"
    if norm_ty in _FLOAT_TYPES and _SIGNED_DEC_RE.match(unescaped):
        return repr(float(unescaped))
    if norm_ty in ("json", "jsonb") and unescaped in ("{}", "[]"):
        return unescaped
    if norm_ty.endswith("[]") and unescaped == "{}":
        return "[]"
    return repr(unescaped)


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
        return _render_str_literal_default(m.group(1).replace("''", "'"), norm_ty, imports)
    imports.add("import pgdorm.migrate as pgm")
    return f"pgm.legacy_default({raw!r})"


def render_default_arg(
    col: ColumnSnapshot,
    *,
    migrate_serial_to_identity: bool,
    migrate_uuid_to_uuidv7: bool = False,
    is_type_table: bool = False,
    imports: set[str],
) -> str | None:
    _ = is_type_table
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
    return (
        SERVER_MANAGED_DEFAULT
        if col.primary_key
        else _render_literal_default(raw, col.pg_type, imports)
    )


def _render_enum_members(
    rows: Sequence[tuple[str, str]],
    *,
    cls_name: str,
    src_name: str,
    warnings: list[str],
) -> tuple[list[str], list[tuple[str, str]]]:
    if not rows:
        warnings.append(
            f"TypeTable {cls_name!r} (from {src_name!r}) has no seeded rows; "
            "emitted placeholder enum member UNKNOWN."
        )
        return ["    UNKNOWN = 0"], []

    lines: list[str] = []
    custom_codes: list[tuple[str, str]] = []
    used: set[str] = set()
    for pk_val, code_val in rows:
        member = _enum_member_name(code_val, used)
        lines.append(f"    {member} = {int(pk_val)}")
        if code_val != member.lower():
            custom_codes.append((member, code_val))
    return lines, custom_codes


def render_type_table_block(
    cls_name: str,
    rows: Sequence[tuple[str, str]],
    warnings: list[str],
    src_name: str,
    *,
    schema: str = "public",
) -> str:
    """Render a unified `class <Name>Type(pg.TypeTable, schema=...[, codes=...]):` IntEnum block."""
    member_lines, custom_codes = _render_enum_members(
        rows, cls_name=cls_name, src_name=src_name, warnings=warnings
    )
    if custom_codes:
        codes_lit = ", ".join(f"{m!r}: {c!r}" for m, c in custom_codes)
        header = f"class {cls_name}(pg.TypeTable, schema={schema!r}, codes={{{codes_lit}}}):"
    else:
        header = f"class {cls_name}(pg.TypeTable, schema={schema!r}):"
    return "\n".join([header, *member_lines])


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
