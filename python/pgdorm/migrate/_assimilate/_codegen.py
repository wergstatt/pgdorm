import keyword
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate._adoption import (
    AdoptionMap,
    PkStrategy,
    ScaffoldMode,
    TableMapping,
    is_legacy_uuid_default,
    suggest_adoption_map,
)
from pgdorm.migrate._assimilate._audit import _is_fk_covered_in_snapshot
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    FkSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    normalize_pg_type,
)

_VARCHAR_RE = re.compile(r"^character varying\((\d+)\)$")
_CHAR_RE = re.compile(r"^character\((\d+)\)$")
_NUMERIC_RE = re.compile(r"^numeric\((\d+)(?:,(\d+))?\)$")
_STR_LIT_RE = re.compile(r"^'((?:[^']|'')*)'(?:::[a-zA-Z0-9_.\"\s\[\]()]+)?$")
_INT_LIT_RE = re.compile(r"^\(?(-?\d+)\)?(?:::[a-zA-Z0-9_.\s]+)?$")
_FLOAT_LIT_RE = re.compile(r"^\(?(-?\d+\.\d+)\)?(?:::[a-zA-Z0-9_.\s]+)?$")
_NON_IDENT_RE = re.compile(r"[^a-zA-Z0-9_]+")

_SCALAR_TYPE_MAP: dict[str, tuple[str, tuple[str, ...]]] = {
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

_ON_DELETE_MAP: dict[str, str] = {
    "NO ACTION": "no_action",
    "RESTRICT": "restrict",
    "CASCADE": "cascade",
    "SET NULL": "set_null",
    "SET DEFAULT": "set_default",
}


@dataclass(frozen=True, kw_only=True, slots=True)
class ScaffoldResult:
    """Generated compliant Python 3.15+ `pgdorm` models and paired `AdoptionMap`."""

    code: str
    adoption_map: AdoptionMap
    table_names: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def snake_to_pascal(name: str) -> str:
    """Convert a `snake_case` table identifier to a PascalCase Python class name."""
    return "".join(part[:1].upper() + part[1:] for part in name.split("_") if part)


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


def _map_pg_type(
    pg_type: str,
    imports: set[str],
    warnings: list[str],
    col_label: str,
    *,
    bind_mode: bool = False,
) -> str:
    norm = normalize_pg_type(pg_type)
    if norm.endswith("[]"):
        inner = _map_pg_type(norm[:-2], imports, warnings, col_label, bind_mode=bind_mode)
        return f"list[{inner}]"
    if bind_mode and norm == "character varying":
        imports.add("from typing import Annotated")
        return "Annotated[str, pg.CustomType(pg_type='character varying')]"
    if norm in _SCALAR_TYPE_MAP:
        py_ty, req_imports = _SCALAR_TYPE_MAP[norm]
        imports.update(req_imports)
        return py_ty
    if m := _VARCHAR_RE.match(norm):
        imports.add("from typing import Annotated")
        return f"Annotated[str, pg.MaxLen(length={m.group(1)})]"
    if m := _CHAR_RE.match(norm):
        imports.add("from typing import Annotated")
        return f"Annotated[str, pg.CustomType(pg_type='character({m.group(1)})')]"
    if m := _NUMERIC_RE.match(norm):
        imports.add("from decimal import Decimal")
        imports.add("from typing import Annotated")
        scale = m.group(2) or "0"
        return f"Annotated[Decimal, pg.Numeric(precision={m.group(1)}, scale={scale})]"
    imports.add("from typing import Annotated")
    warnings.append(
        f"Column {col_label} uses custom/unmapped PostgreSQL type {pg_type!r}; "
        "emitted Annotated[str, pg.CustomType(...)]."
    )
    return f"Annotated[str, pg.CustomType(pg_type={norm!r})]"


def _render_default_arg(
    col: ColumnSnapshot,
    *,
    migrate_serial_to_identity: bool,
    migrate_uuid_to_uuidv7: bool = False,
    imports: set[str],
) -> str | None:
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
    if low in ("now()", "current_timestamp"):
        return "pg.now()"
    if low == "uuidv7()":
        return "pg.uuidv7()"
    if low == "true":
        return "pg.default_literal(True)"
    if low == "false":
        return "pg.default_literal(False)"
    if m := _INT_LIT_RE.match(raw):
        return f"pg.default_literal({int(m.group(1))})"
    if m := _FLOAT_LIT_RE.match(raw):
        norm_ty = normalize_pg_type(col.pg_type)
        if norm_ty.startswith("numeric"):
            imports.add("from decimal import Decimal")
            return f"pg.default_literal(Decimal({m.group(1)!r}))"
        return f"pg.default_literal({float(m.group(1))!r})"
    if m := _STR_LIT_RE.match(raw):
        unescaped = m.group(1).replace("''", "'")
        return f"pg.default_literal({unescaped!r})"
    return f"pg.default_expr({raw!r})"


def _project_table(
    tbl: TableSnapshot,
    mapping: TableMapping,
    table_renames: Mapping[str, str],
    col_renames: Mapping[str, Mapping[str, str]],
    schema: str,
) -> tuple[TableSnapshot, tuple[str, ...]]:
    """Project a live `TableSnapshot` into its target assimilated naming & PK layout."""
    c_map = mapping.columns
    target_name = mapping.target
    cols: list[ColumnSnapshot] = []
    demoted_pk_cols: tuple[str, ...] = ()

    if mapping.pk_strategy == "add_surrogate":
        old_pk = tuple(c_map.get(c, c) for c in tbl.pk_columns())
        part_cols_renamed = (
            tuple(c_map.get(c, c) for c in tbl.partition_by.columns)
            if tbl.partition_by is not None
            else ()
        )
        part_col_set = set(part_cols_renamed)
        demoted_pk_cols = () if part_col_set else old_pk
        surrogate_name = f"{target_name}_id"
        if mapping.surrogate_pk == "uuidv7":
            cols.append(
                ColumnSnapshot(
                    name=surrogate_name,
                    pg_type="uuid",
                    nullable=False,
                    primary_key=True,
                    identity=False,
                    default_sql="uuidv7()",
                )
            )
        else:
            cols.append(
                ColumnSnapshot(
                    name=surrogate_name,
                    pg_type="bigint",
                    nullable=False,
                    primary_key=True,
                    identity=True,
                )
            )
        for c in tbl.columns:
            renamed_c = c_map.get(c.name, c.name)
            cols.append(
                ColumnSnapshot(
                    name=renamed_c,
                    pg_type=c.pg_type,
                    nullable=c.nullable,
                    primary_key=(renamed_c in part_col_set),
                    identity=c.identity,
                    default_sql=c.default_sql,
                    generated_expr=c.generated_expr,
                    generated_stored=c.generated_stored,
                )
            )
        proj_pk_order = (surrogate_name, *(pc for pc in part_cols_renamed if pc != surrogate_name))
    else:
        for c in tbl.columns:
            cols.append(
                ColumnSnapshot(
                    name=c_map.get(c.name, c.name),
                    pg_type=c.pg_type,
                    nullable=c.nullable,
                    primary_key=c.primary_key,
                    identity=c.identity,
                    default_sql=c.default_sql,
                    generated_expr=c.generated_expr,
                    generated_stored=c.generated_stored,
                )
            )
        proj_pk_order = tuple(c_map.get(c, c) for c in tbl.pk_columns())

    fks: list[FkSnapshot] = []
    for fk in tbl.foreign_keys:
        local_cols = tuple(c_map.get(c, c) for c in fk.columns)
        if (fk.ref_schema or schema) == schema and fk.ref_table in table_renames:
            ref_tbl = table_renames[fk.ref_table]
            ref_cmap = col_renames.get(fk.ref_table, {})
            ref_cols = tuple(ref_cmap.get(c, c) for c in fk.ref_columns)
        else:
            ref_tbl = fk.ref_table
            ref_cols = fk.ref_columns
        fks.append(
            FkSnapshot(
                name=fk.name,
                columns=local_cols,
                ref_schema=fk.ref_schema,
                ref_table=ref_tbl,
                ref_columns=ref_cols,
                on_delete=fk.on_delete,
                validated=fk.validated,
            )
        )

    from pgdorm.migrate._catalog import (
        CheckSnapshot,
        IndexSnapshot,
        PartitionSnapshot,
        TemporalSnapshot,
        UniqueSnapshot,
    )

    uniques = tuple(
        UniqueSnapshot(name=u.name, columns=tuple(c_map.get(c, c) for c in u.columns))
        for u in tbl.unique_constraints
    )
    indexes = tuple(
        IndexSnapshot(
            name=idx.name,
            columns=tuple(c_map.get(c, c) for c in idx.columns),
            unique=idx.unique,
            where_sql=idx.where_sql,
            valid=idx.valid,
        )
        for idx in tbl.indexes
    )
    checks = tuple(CheckSnapshot(name=ck.name, expr_sql=ck.expr_sql) for ck in tbl.checks)
    temporals = tuple(
        TemporalSnapshot(
            name=tc.name,
            columns=tuple(c_map.get(c, c) for c in tc.columns),
            range_column=c_map.get(tc.range_column, tc.range_column),
            is_primary_key=tc.is_primary_key,
        )
        for tc in tbl.temporal_constraints
    )
    part = (
        PartitionSnapshot(
            strategy=tbl.partition_by.strategy,
            columns=tuple(c_map.get(c, c) for c in tbl.partition_by.columns),
        )
        if tbl.partition_by is not None
        else None
    )
    return (
        TableSnapshot(
            name=target_name,
            columns=tuple(cols),
            primary_key_columns=proj_pk_order,
            primary_key_name=tbl.primary_key_name,
            foreign_keys=tuple(fks),
            unique_constraints=uniques,
            indexes=indexes,
            checks=checks,
            temporal_constraints=temporals,
            partition_by=part,
        ),
        demoted_pk_cols,
    )


def _topo_order_tables(
    projected: Mapping[str, TableSnapshot],
    type_table_targets: frozenset[str],
    schema: str,
) -> list[str]:
    """Order tables so parents precede children; break cycles deterministically."""
    deps: dict[str, set[str]] = {t: set() for t in projected}
    for tname, tbl in projected.items():
        for fk in tbl.foreign_keys:
            if (
                (fk.ref_schema or schema) == schema
                and fk.ref_table in projected
                and fk.ref_table != tname
            ):
                deps[tname].add(fk.ref_table)

    ordered: list[str] = []
    remaining = set(projected)
    while remaining:
        ready = sorted(t for t in remaining if not (deps[t] & remaining))
        # Emit TypeTables before regular tables when both are ready.
        ready.sort(key=lambda t: (0 if t in type_table_targets else 1, t))
        if ready:
            pick = ready[0]
        else:
            # Break FK cycle deterministically by name.
            pick = sorted(remaining, key=lambda t: (0 if t in type_table_targets else 1, t))[0]
        ordered.append(pick)
        remaining.remove(pick)
    return ordered


def _render_type_table_enum(
    cls_name: str,
    pk_pg_type: str,
    rows: Sequence[tuple[str, str]],
    imports: set[str],
    warnings: list[str],
    src_name: str,
) -> tuple[str, str, str | None, str]:
    """Return `(enum_cls_name, enum_code_block, codes_kwarg, pk_py_type)`."""
    base = cls_name.removesuffix("Type")
    enum_cls = f"{base}Kind"
    norm_pk = normalize_pg_type(pk_pg_type)
    is_uuid = norm_pk == "uuid"
    if is_uuid:
        imports.add("from enum import Enum")
        imports.add("from uuid import UUID")
        enum_base = "Enum"
        pk_py = "UUID"
    else:
        imports.add("from enum import IntEnum")
        enum_base = "IntEnum"
        pk_py = {"smallint": "pg.Int2", "bigint": "pg.BigInt"}.get(norm_pk, enum_cls)

    lines = [f"class {enum_cls}({enum_base}):"]
    custom_codes: list[tuple[str, str]] = []
    used: set[str] = set()
    if not rows:
        warnings.append(
            f"TypeTable {cls_name!r} (from {src_name!r}) has no seeded rows; "
            "emitted placeholder enum member UNKNOWN."
        )
        if is_uuid:
            lines.append('    UNKNOWN = UUID("00000000-0000-0000-0000-000000000000")')
        else:
            lines.append("    UNKNOWN = 0")
    else:
        for pk_val, code_val in rows:
            member = _enum_member_name(code_val, used)
            if is_uuid:
                lines.append(f"    {member} = UUID({pk_val!r})")
            else:
                lines.append(f"    {member} = {int(pk_val)}")
            if code_val != member.lower():
                custom_codes.append((member, code_val))

    codes_arg: str | None = None
    if custom_codes:
        pairs = ", ".join(f"{enum_cls}.{m}: {c!r}" for m, c in custom_codes)
        codes_arg = f"codes={{{pairs}}}"
    return enum_cls, "\n".join(lines), codes_arg, pk_py


def _render_adoption_map(adoption: AdoptionMap) -> str:
    lines = ["ADOPTION_MAP = pgm.AdoptionMap("]
    if adoption.tables:
        lines.append("    tables={")
        for src in sorted(adoption.tables):
            m = adoption.tables[src]
            parts = [f"target={m.target!r}"]
            if m.columns:
                cols_s = ", ".join(f"{k!r}: {v!r}" for k, v in sorted(m.columns.items()))
                parts.append(f"columns={{{cols_s}}}")
            if m.as_type_table:
                parts.append("as_type_table=True")
            if m.pk_strategy != "keep":
                parts.append(f"pk_strategy={m.pk_strategy!r}")
            if m.migrate_serial_to_identity:
                parts.append("migrate_serial_to_identity=True")
            if m.migrate_uuid_to_uuidv7:
                parts.append("migrate_uuid_to_uuidv7=True")
            if m.surrogate_pk != "bigint":
                parts.append(f"surrogate_pk={m.surrogate_pk!r}")
            lines.append(f"        {src!r}: pgm.TableMapping({', '.join(parts)}),")
        lines.append("    },")
    if adoption.ignore_tables:
        ign = ", ".join(repr(t) for t in sorted(adoption.ignore_tables))
        lines.append(f"    ignore_tables=frozenset({{{ign}}}),")
    lines.append(")")
    return "\n".join(lines)


def _needs_strict_pk_off(tbl: TableSnapshot, *, is_type_table: bool) -> bool:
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


def scaffold_models(
    snapshot: SchemaSnapshot,
    *,
    adoption: AdoptionMap | None = None,
    type_table_rows: Mapping[str, Sequence[tuple[str, str]]] = {},
    mode: ScaffoldMode = "assimilate",
    emit_app: bool = True,
) -> ScaffoldResult:
    """Generate Python 3.15+ `pg.Table` / `pg.TypeTable` code from a schema snapshot."""
    eff_adoption = adoption if adoption is not None else suggest_adoption_map(snapshot, mode=mode)
    bind_mode = mode == "bind"
    table_renames: dict[str, str] = {}
    col_renames: dict[str, Mapping[str, str]] = {}
    src_by_target: dict[str, str] = {}
    mapping_by_target: dict[str, TableMapping] = {}

    for src in sorted(snapshot.tables):
        if src in eff_adoption.ignore_tables:
            continue
        default_pk: PkStrategy = "keep" if bind_mode else "rename"
        m = eff_adoption.tables.get(src, TableMapping(target=src, pk_strategy=default_pk))
        table_renames[src] = m.target
        col_renames[src] = m.columns
        src_by_target[m.target] = src
        mapping_by_target[m.target] = m

    projected: dict[str, TableSnapshot] = {}
    demoted_pks: dict[str, tuple[str, ...]] = {}
    for src, target in table_renames.items():
        proj_tbl, demoted = _project_table(
            snapshot.tables[src],
            mapping_by_target[target],
            table_renames,
            col_renames,
            snapshot.schema,
        )
        projected[target] = proj_tbl
        if demoted:
            demoted_pks[target] = demoted

    tt_targets = frozenset(t for t, m in mapping_by_target.items() if m.as_type_table)
    ordered_targets = _topo_order_tables(projected, tt_targets, snapshot.schema)
    cls_by_target = {t: snake_to_pascal(t) for t in ordered_targets}
    emitted_so_far: set[str] = set()

    imports: set[str] = set()
    warnings: list[str] = []
    blocks: list[str] = []

    for target in ordered_targets:
        tbl = projected[target]
        src = src_by_target[target]
        mapping = mapping_by_target[target]
        cls_name = cls_by_target[target]
        is_tt = mapping.as_type_table

        # Identify single-column inline FKs vs table-level constraints.
        inline_fk_by_col: dict[str, FkSnapshot] = {}
        table_fks: list[FkSnapshot] = []
        deferred_fk_comments: list[str] = []
        preserved_constraints: list[str] = []
        fk_auto_index_names: set[str] = set()

        for fk in tbl.foreign_keys:
            if (fk.ref_schema or snapshot.schema) != snapshot.schema:
                warnings.append(
                    f"Table {cls_name} FK {fk.name!r} targets external schema "
                    f"{fk.ref_schema!r}.{fk.ref_table!r}; preserved untouched in DB."
                )
                deferred_fk_comments.append(
                    f"# Preserved external FK {fk.name!r}: {fk.columns} -> "
                    f"{fk.ref_schema}.{fk.ref_table}({', '.join(fk.ref_columns)})"
                )
                preserved_constraints.append(fk.name)
                continue
            if fk.ref_table not in emitted_so_far and fk.ref_table != target:
                warnings.append(
                    f"Table {cls_name} FK {fk.name!r} closes an FK cycle to "
                    f"{cls_by_target.get(fk.ref_table, fk.ref_table)}; preserved untouched in DB."
                )
                deferred_fk_comments.append(
                    f"# Preserved cycle FK {fk.name!r}: {fk.columns} -> "
                    f"{fk.ref_table}({', '.join(fk.ref_columns)})"
                )
                preserved_constraints.append(fk.name)
                continue
            col_obj = tbl.column_map().get(fk.columns[0]) if len(fk.columns) == 1 else None
            can_inline = (
                len(fk.columns) == 1
                and fk.ref_table != target
                and fk.columns[0] not in inline_fk_by_col
                and col_obj is not None
                and col_obj.default_sql is None
                and not col_obj.primary_key
                and not col_obj.identity
            )
            if can_inline:
                inline_fk_by_col[fk.columns[0]] = fk
                if not bind_mode:
                    fk_auto_index_names.add(f"idx_{target}_{fk.columns[0]}")
            else:
                table_fks.append(fk)
                if not bind_mode:
                    fk_auto_index_names.add(f"idx_{target}_{'_'.join(fk.columns)}")

        header_kwargs: list[str] = []
        pk_py_override: str | None = None
        if is_tt:
            pk_cols = [c for c in tbl.columns if c.primary_key]
            pk_pg = pk_cols[0].pg_type if pk_cols else "integer"
            enum_cls, enum_block, codes_arg, pk_py_override = _render_type_table_enum(
                cls_name,
                pk_pg,
                type_table_rows.get(src, ()),
                imports,
                warnings,
                src,
            )
            blocks.append(enum_block)
            base_cls = "pg.TypeTable"
            header_kwargs.append(f"enum={enum_cls}")
            if codes_arg is not None:
                header_kwargs.append(codes_arg)
        else:
            base_cls = "pg.Table"

        if bind_mode and _needs_strict_pk_off(tbl, is_type_table=is_tt):
            header_kwargs.append("strict_pk=False")

        if preserved_constraints:
            pc_items = ", ".join(repr(c) for c in sorted(preserved_constraints))
            pc_tuple = f"({pc_items},)" if len(preserved_constraints) == 1 else f"({pc_items})"
            header_kwargs.append(f"preserved_constraints={pc_tuple}")

        if tbl.partition_by is not None:
            strat = tbl.partition_by.strategy.lower()
            pcols = ", ".join(repr(c) for c in tbl.partition_by.columns)
            header_kwargs.append(f"partition_by=pg.PartitionBy.{strat}({pcols})")

        hdr_args = ", ".join([base_cls, *header_kwargs])
        cls_lines = [f"class {cls_name}({hdr_args}):"]
        for cmt in deferred_fk_comments:
            cls_lines.append(f"    {cmt}")

        pk_cols_list = list(tbl.pk_columns())
        has_temporal_pk = any(tc.is_primary_key for tc in tbl.temporal_constraints)
        multi_pk = len(pk_cols_list) > 1 and not has_temporal_pk

        for col in tbl.columns:
            # TypeTable always inherits `code: Col[str] = col(unique=True)` (`TEXT`); legacy
            # `varchar(N)` lookup code columns widen cleanly to `text` during assimilation.
            if is_tt and col.name == "code":
                continue

            if is_tt and col.primary_key and pk_py_override is not None:
                py_ty = pk_py_override
            else:
                py_ty = _map_pg_type(
                    col.pg_type, imports, warnings, f"{cls_name}.{col.name}", bind_mode=bind_mode
                )

            ann_ty = f"{py_ty} | None" if col.nullable else py_ty

            if col.generated_expr is not None:
                gen_mode = "stored" if col.generated_stored else "virtual"
                rhs = f"pg.generated({col.generated_expr!r}, mode={gen_mode!r})"
            elif col.primary_key and not multi_pk and not has_temporal_pk:
                def_arg = _render_default_arg(
                    col,
                    migrate_serial_to_identity=mapping.migrate_serial_to_identity,
                    migrate_uuid_to_uuidv7=mapping.migrate_uuid_to_uuidv7,
                    imports=imports,
                )
                rhs = f"pg.pk(default={def_arg})" if def_arg else "pg.pk()"
            elif col.name in inline_fk_by_col:
                fk = inline_fk_by_col[col.name]
                ref_cls = cls_by_target[fk.ref_table]
                fk_args = [f"{ref_cls}.{fk.ref_columns[0]}"]
                on_del = _ON_DELETE_MAP.get(fk.on_delete or "")
                if on_del and on_del != "no_action":
                    fk_args.append(f"on_delete={on_del!r}")
                if bind_mode and not _is_fk_covered_in_snapshot(tbl, fk.columns):
                    fk_args.append("auto_index=False")
                if col.nullable:
                    fk_args.append("default=None")
                rhs = f"pg.fk({', '.join(fk_args)})"
            else:
                col_args: list[str] = []
                def_arg = _render_default_arg(
                    col,
                    migrate_serial_to_identity=mapping.migrate_serial_to_identity,
                    imports=imports,
                )
                if def_arg:
                    col_args.append(f"default={def_arg}")
                elif col.nullable:
                    col_args.append("default=None")
                rhs = f"pg.col({', '.join(col_args)})"

            cls_lines.append(f"    {col.name}: pg.Col[{ann_ty}] = {rhs}")

        constraints: list[str] = []
        if multi_pk:
            pk_args = ", ".join(repr(c) for c in pk_cols_list)
            constraints.append(f"pg.PrimaryKey({pk_args})")

        seen_unique_cols: set[tuple[str, ...]] = set()
        if is_tt:
            seen_unique_cols.add(("code",))
        for uq in tbl.unique_constraints:
            if uq.columns in seen_unique_cols:
                continue
            seen_unique_cols.add(uq.columns)
            ucols = ", ".join(repr(c) for c in uq.columns)
            constraints.append(f"pg.Unique({ucols}, name={uq.name!r})")

        if target in demoted_pks and demoted_pks[target] not in seen_unique_cols:
            dcols = ", ".join(repr(c) for c in demoted_pks[target])
            constraints.append(f"pg.Unique({dcols})")
            seen_unique_cols.add(demoted_pks[target])

        for fk in table_fks:
            lrefs = ", ".join(repr(c) for c in fk.columns)
            lrefs_t = f"({lrefs},)" if len(fk.columns) == 1 else f"({lrefs})"
            if fk.ref_table == target:
                rrefs = ", ".join(repr(c) for c in fk.ref_columns)
            else:
                ref_cls = cls_by_target[fk.ref_table]
                rrefs = ", ".join(f"{ref_cls}.{c}" for c in fk.ref_columns)
            rrefs_t = f"({rrefs},)" if len(fk.ref_columns) == 1 else f"({rrefs})"
            fk_parts = [f"local_refs={lrefs_t}", f"ref_cols={rrefs_t}"]
            on_del = _ON_DELETE_MAP.get(fk.on_delete or "")
            if on_del and on_del != "no_action":
                fk_parts.append(f"on_delete={on_del!r}")
            if bind_mode and not _is_fk_covered_in_snapshot(tbl, fk.columns):
                fk_parts.append("auto_index=False")
            fk_parts.append(f"name={fk.name!r}")
            constraints.append(f"pg.ForeignKey({', '.join(fk_parts)})")

        for tc in tbl.temporal_constraints:
            t_cls = "pg.TemporalPrimaryKey" if tc.is_primary_key else "pg.TemporalUnique"
            tcols = ", ".join(repr(c) for c in (*tc.columns, tc.range_column))
            constraints.append(f"{t_cls}({tcols}, name={tc.name!r})")

        for ck in tbl.checks:
            constraints.append(f"pg.Check(expr_sql={ck.expr_sql!r}, name={ck.name!r})")

        for idx in tbl.indexes:
            if idx.name in fk_auto_index_names and not idx.unique and idx.where_sql is None:
                continue
            icols = ", ".join(repr(c) for c in idx.columns)
            i_parts = [icols, f"name={idx.name!r}"]
            if idx.unique:
                i_parts.append("unique=True")
            if idx.where_sql is not None:
                i_parts.append(f"where={idx.where_sql!r}")
            constraints.append(f"pg.Index({', '.join(i_parts)})")

        if constraints:
            cls_lines.append("    __constraints__ = (")
            for c_expr in constraints:
                cls_lines.append(f"        {c_expr},")
            cls_lines.append("    )")

        blocks.append("\n".join(cls_lines))
        emitted_so_far.add(target)

    header_lines: list[str] = []
    if imports:
        header_lines.extend(sorted(imports))
        header_lines.append("")
    header_lines.append("import pgdorm as pg")
    if emit_app:
        header_lines.append("import pgdorm.migrate as pgm")

    sections = ["\n".join(header_lines), *blocks]
    if emit_app:
        sections.append(_render_adoption_map(eff_adoption))
        tbl_cls_list = ", ".join(cls_by_target[t] for t in ordered_targets)
        tbl_tuple = f"({tbl_cls_list},)" if len(ordered_targets) == 1 else f"({tbl_cls_list})"
        app_parts = [f"tables={tbl_tuple}"]
        if eff_adoption.ignore_tables:
            ign = ", ".join(repr(t) for t in sorted(eff_adoption.ignore_tables))
            app_parts.append(f"ignore_tables=frozenset({{{ign}}})")
        sections.append(f"APP = pgm.MigrationApp({', '.join(app_parts)})")

    code = "\n\n\n".join(sections) + "\n"
    return ScaffoldResult(
        code=code,
        adoption_map=eff_adoption,
        table_names=tuple(ordered_targets),
        warnings=tuple(warnings),
    )
