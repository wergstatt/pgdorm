import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar, Literal, Self
from uuid import UUID

from pgdorm._pgdorm import RustCompiledDdl, create_extension_ddl, lookup_builtin_func
from pgdorm.enums import IndexMethod, IndexOrder, OnDelete, Volatility
from pgdorm.migrate._catalog import (
    NUMERIC_PREC_RE,
    PG_MAX_IDENT_BYTES,
    VARCHAR_LEN_RE,
    ColumnSnapshot,
    CreateIndexDdlSpec,
    DdlAction,
    DdlColSpec,
    FkSnapshot,
    HazardLevel,
    IndexSnapshot,
    IrreversibleMigrationError,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    normalize_pg_type,
    validate_opclass,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._serde import decode_op_fields
from pgdorm.migrate.enums import DependencyState
from pgdorm.model import EXTENSION_SCHEMA, DdlFkSpec, JsonValue
from pgdorm.routine import registered_functions

type _SeqDataType = Literal["smallint", "integer", "bigint"]

_NEXTVAL_RE = re.compile(r"^\s*nextval\(\s*'((?:[^']|'')+)'(?:::regclass)?\s*\)\s*$", re.IGNORECASE)
_IDENT_PART_RE = re.compile(r'"((?:[^"]|"")+)"|([^".\s]+)')
_IDENT_RE = re.compile(r'"([^"]+)"|\b([a-z_][a-z0-9_]*)\b', re.IGNORECASE)
_SINGLE_QUOTED_RE = re.compile(r"'(?:[^']|'')*'")
_CALL_IDENT_RE = re.compile(r"\b([a-z_][a-z0-9_$]*(?:\.[a-z_][a-z0-9_$]*)?)\s*\(", re.IGNORECASE)
_NON_FUNC_CALL_TOKENS = frozenset(
    {
        "all",
        "and",
        "any",
        "array",
        "as",
        "bit",
        "by",
        "case",
        "cast",
        "char",
        "character",
        "decimal",
        "distinct",
        "double",
        "else",
        "except",
        "exists",
        "filter",
        "float",
        "from",
        "having",
        "in",
        "intersect",
        "interval",
        "into",
        "join",
        "not",
        "numeric",
        "on",
        "or",
        "over",
        "partition",
        "qualify",
        "returning",
        "row",
        "select",
        "set",
        "some",
        "then",
        "time",
        "timestamp",
        "timestamptz",
        "union",
        "using",
        "values",
        "varbit",
        "varchar",
        "varying",
        "when",
        "where",
        "with",
    }
)

_SEQ_DATA_TYPES: frozendict[str, _SeqDataType] = frozendict(
    {
        "smallint": "smallint",
        "int2": "smallint",
        "integer": "integer",
        "int4": "integer",
        "int": "integer",
    }
)
NORM_TO_WIRE_TYPE: frozendict[str, str] = frozendict(
    {"smallint": "int2", "integer": "int4", "bigint": "int8", "uuid": "uuid", "text": "text"}
)


def split_table(
    table: str, default_schema: str, explicit_schema: str | None = None
) -> tuple[str, str]:
    if explicit_schema:
        return explicit_schema, table.rsplit(".", 1)[-1]
    if "." in table:
        sch, bare = table.split(".", 1)
        return sch, bare
    return default_schema, table


def hazard(
    level: HazardLevel,
    code: str,
    table: str | None,
    message: str,
    suggestion: str | None = None,
) -> MigrationHazard:
    return MigrationHazard(
        level=level, code=code, table=table, message=message, suggestion=suggestion
    )


def _split_regclass_ident(raw: str) -> tuple[str | None, str] | None:
    parts: list[str] = []
    pos = 0
    while pos < len(raw):
        if (match := _IDENT_PART_RE.match(raw, pos)) is None:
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
    return (parts[0], parts[1]) if len(parts) == 2 else None


def parse_nextval_sequence(default_sql: str | None) -> tuple[str | None, str] | None:
    if default_sql is None or (match := _NEXTVAL_RE.match(default_sql)) is None:
        return None
    return _split_regclass_ident(match.group(1).replace("''", "'").strip())


def sequence_data_type(pg_type: str) -> _SeqDataType:
    return _SEQ_DATA_TYPES.get(pg_type.strip().lower(), "bigint")


def sequence_ddls_for_columns(
    columns: Sequence[ColumnSnapshot], *, table_schema: str, table_name: str
) -> tuple[list[RustCompiledDdl], list[RustCompiledDdl]]:
    before: list[RustCompiledDdl] = []
    after: list[RustCompiledDdl] = []
    for col in columns:
        if (parsed := parse_nextval_sequence(col.default_sql)) is None:
            continue
        seq_schema = parsed[0] or table_schema
        before.append(
            RustCompiledDdl.create_sequence(
                seq_schema,
                parsed[1],
                data_type=sequence_data_type(col.pg_type),
                if_not_exists=True,
            )
        )
        after.append(
            RustCompiledDdl.alter_sequence_owned_by(
                seq_schema, parsed[1], table_schema, table_name, col.name
            )
        )
    return before, after


@dataclass(frozen=True, kw_only=True, slots=True)
class CompileContext:
    schema: str
    online: bool
    is_new_table: bool
    op_hazards: tuple[MigrationHazard, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OperationDependency:
    """Typed resource state produced or required by a `MigrationOp`."""

    kind: str
    schema: str
    table: str
    name: str
    state: DependencyState


def dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = DependencyState.PRESENT,
) -> OperationDependency:
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


def dep_absent(kind: str, schema: str, table: str, name: str = "") -> OperationDependency:
    return OperationDependency(
        kind=kind, schema=schema, table=table, name=name, state=DependencyState.ABSENT
    )


def uq_cols_key(cols: tuple[str, ...]) -> str:
    return ",".join(sorted(cols))


def expr_referenced_columns(expr_sql: str, known_columns: set[str]) -> frozenset[str]:
    """Extract column names from `known_columns` referenced in a SQL expression."""
    return frozenset(
        ident
        for m in _IDENT_RE.finditer(expr_sql)
        if (ident := m.group(1) or m.group(2)) in known_columns
    )


def _is_non_volatile_callee(lower: str) -> bool:
    if lookup_builtin_func(lower) is not None:
        return True
    reg = registered_functions()
    key = lower if "." in lower else f"public.{lower}"
    if (udf := reg.get(key)) is not None:
        return bool(udf.variants) and all(
            v.volatility in (Volatility.IMMUTABLE, Volatility.STABLE) for v in udf.variants
        )
    return False


def _iter_default_callees(default_sql: str) -> tuple[str, ...]:
    stripped_lower = _SINGLE_QUOTED_RE.sub("''", default_sql).lower()
    return tuple(
        name
        for match in _CALL_IDENT_RE.finditer(stripped_lower)
        if (name := match.group(1)) not in _NON_FUNC_CALL_TOKENS
    )


def is_volatile_default(default_sql: str | None) -> bool:
    if not default_sql:
        return False
    return any(not _is_non_volatile_callee(name) for name in _iter_default_callees(default_sql))


def _is_safe_varchar_widening(old_n: str, new_n: str) -> bool:
    if old_n == "character varying" and new_n == "text":
        return True
    old_vc = VARCHAR_LEN_RE.match(old_n)
    if not old_vc:
        return False
    if new_n == "text":
        return True
    new_vc = VARCHAR_LEN_RE.match(new_n)
    return bool(new_vc and int(new_vc.group(1)) >= int(old_vc.group(1)))


def _is_safe_numeric_widening(old_n: str, new_n: str) -> bool:
    old_num = NUMERIC_PREC_RE.match(old_n)
    if not old_num:
        return False
    if new_n == "numeric":
        return True
    new_num = NUMERIC_PREC_RE.match(new_n)
    if not new_num:
        return False
    return int(new_num.group(2) or 0) == int(old_num.group(2) or 0) and int(
        new_num.group(1)
    ) >= int(old_num.group(1))


def is_safe_type_widening(old_type: str | None, new_type: str) -> bool:
    """Return True for PostgreSQL zero-rewrite binary-compatible type widenings."""
    if not old_type:
        return False
    old_n, new_n = normalize_pg_type(old_type), normalize_pg_type(new_type)
    return (
        old_n == new_n
        or _is_safe_varchar_widening(old_n, new_n)
        or _is_safe_numeric_widening(old_n, new_n)
    )


def ident_len_hazards(name: str, table: str) -> tuple[MigrationHazard, ...]:
    if len(name.encode("utf-8")) <= PG_MAX_IDENT_BYTES:
        return ()
    return (
        hazard(
            HazardLevel.BREAKING,
            "identifier_too_long",
            table,
            f"Identifier {name!r} exceeds PostgreSQL's 63-byte NAMEDATALEN limit "
            "and would be silently truncated.",
            f"Shorten identifier to <= 63 bytes (e.g. {clamp_pg_ident(name)!r}).",
        ),
    )


def resolve_table_key(snap: SchemaSnapshot, table: str, schema: str | None = None) -> str:
    if table in snap.tables:
        return table
    eff_schema = schema or snap.schema
    if "." in table:
        tbl_schema, bare = table.split(".", 1)
        if tbl_schema == eff_schema and bare in snap.tables:
            return bare
    qualified = f"{eff_schema}.{table}"
    return qualified if qualified in snap.tables else table


def require_table(
    snap: SchemaSnapshot, table: str, op_kind: str, *, schema: str | None = None
) -> TableSnapshot:
    tbl = snap.tables.get(resolve_table_key(snap, table, schema))
    if tbl is None:
        raise MigrationError(f"Cannot apply {op_kind}: table {table!r} does not exist")
    return tbl


def lookup_before_table(
    before: SchemaSnapshot, table: str, *, schema: str | None = None
) -> TableSnapshot | None:
    return before.tables.get(resolve_table_key(before, table, schema))


def require_before_table(
    before: SchemaSnapshot, table: str, op_kind: str, *, schema: str | None = None
) -> TableSnapshot:
    tbl = lookup_before_table(before, table, schema=schema)
    if tbl is None:
        raise IrreversibleMigrationError(
            f"Cannot reverse {op_kind!r}: table {table!r} is missing from before snapshot."
        )
    return tbl


def require_before_column(
    before: SchemaSnapshot, table: str, column: str, op_kind: str
) -> tuple[TableSnapshot, ColumnSnapshot]:
    tbl = require_before_table(before, table, op_kind)
    col = tbl.column_map().get(column)
    if col is None:
        raise IrreversibleMigrationError(
            f"Cannot reverse {op_kind!r}: column {table}.{column} is missing from before snapshot."
        )
    return tbl, col


def with_table(snap: SchemaSnapshot, tbl: TableSnapshot) -> SchemaSnapshot:
    key = (
        f"{tbl.schema}.{tbl.name}"
        if tbl.schema and (len(snap.schemas) > 1 or f"{tbl.schema}.{tbl.name}" in snap.tables)
        else tbl.name
    )
    return replace(snap, tables={**snap.tables, key: tbl})


def rename_in_tuple(items: tuple[str, ...], old: str, new: str) -> tuple[str, ...]:
    return tuple(new if x == old else x for x in items)


def update_column(
    snap: SchemaSnapshot,
    table: str,
    column: str,
    op_kind: str,
    fn: Callable[[ColumnSnapshot], ColumnSnapshot],
) -> SchemaSnapshot:
    tbl = require_table(snap, table, op_kind)
    if column not in tbl.column_map():
        raise MigrationError(f"Cannot apply {op_kind}: {table}.{column} does not exist")
    new_cols = tuple(fn(col) if col.name == column else col for col in tbl.columns)
    return with_table(snap, replace(tbl, columns=new_cols))


def col_spec(col: ColumnSnapshot) -> DdlColSpec:
    validate_sql_fragment(col.default_sql, label=f"default on {col.name!r}")
    validate_sql_fragment(col.generated_expr, label=f"generated expression on {col.name!r}")
    return DdlColSpec(
        name=col.name,
        pg_type=col.pg_type,
        nullable=col.nullable,
        identity=col.identity,
        default_sql=col.default_sql,
        generated_expr=col.generated_expr,
        generated_stored=col.generated_stored,
    )


def _parse_on_delete(raw: str | None) -> tuple[OnDelete | None, tuple[str, ...]]:
    if not raw:
        return None, ()
    s = raw.strip()
    if s.upper().startswith("SET NULL") and "(" in s and s.endswith(")"):
        inner = s[s.index("(") + 1 : -1]
        cols = tuple(
            p[1:-1].replace('""', '"') if len(p) >= 2 and p[0] == p[-1] == '"' else p
            for part in inner.split(",")
            if (p := part.strip())
        )
        return OnDelete.SET_NULL, cols
    return OnDelete(s.lower().replace(" ", "_")), ()


def fk_spec(fk: FkSnapshot) -> DdlFkSpec:
    on_del, on_del_cols = _parse_on_delete(fk.on_delete)
    return DdlFkSpec(
        name=fk.name,
        columns=list(fk.columns),
        ref_schema=fk.ref_schema,
        ref_table=fk.ref_table,
        ref_columns=list(fk.ref_columns),
        on_delete=on_del,
        on_delete_columns=on_del_cols,
        deferrable=fk.deferrable,
        initially_deferred=fk.initially_deferred,
        enforced=fk.enforced,
    )


def index_ddl_spec(
    schema: str, table: str, idx: IndexSnapshot, *, concurrently: bool = False
) -> CreateIndexDdlSpec:
    validate_opclass(idx.opclass)
    validate_sql_fragment(idx.where_sql, label=f"index WHERE on {idx.name!r}")
    for e in idx.exprs:
        validate_sql_fragment(e, label=f"index expression on {idx.name!r}")
    return CreateIndexDdlSpec(
        schema=schema,
        table=table,
        name=idx.name,
        columns=list(idx.columns),
        unique=idx.unique,
        nulls_not_distinct=idx.nulls_not_distinct,
        concurrently=concurrently,
        where_sql=idx.where_sql,
        column_orders=[IndexOrder(o) for o in idx.column_orders] or None,
        using=IndexMethod(idx.using.lower()),
        opclass=idx.opclass,
        exprs=list(idx.exprs),
    )


def parse_seed_pk(raw: str, pg_type: str) -> int | UUID | str:
    if pg_type in ("smallint", "integer", "bigint"):
        return int(raw)
    return UUID(raw) if pg_type == "uuid" else raw


def max_hazard_level(hazards: tuple[MigrationHazard, ...]) -> HazardLevel:
    return max((h.level for h in hazards), default=HazardLevel.SAFE)


class _BaseOp:
    __slots__ = ()
    op_kind: ClassVar[str]

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> Self:
        return cls(**decode_op_fields(cls, data))

    @property
    def target_table(self) -> str | None:
        return None

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return snapshot

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ()

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset()

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        raise NotImplementedError  # pragma: no cover

    def reverse(self, before: SchemaSnapshot) -> Sequence[_BaseOp]:
        raise IrreversibleMigrationError(
            f"Operation {self.op_kind!r} is irreversible and cannot be rolled back automatically."
        )

    def _step(
        self,
        ddl: RustCompiledDdl,
        desc: str,
        *,
        lock: LockMode = LockMode.ACCESS_EXCLUSIVE,
        hazard: HazardLevel = HazardLevel.SAFE,
        op_kind: str | None = None,
        transactional: bool = True,
        separate_tx: bool = False,
        retry: bool = False,
    ) -> MigrationStep:
        return MigrationStep(
            action=DdlAction(ddl=ddl),
            description=desc,
            op_kind=op_kind or self.op_kind,
            target_table=self.target_table,
            transactional=transactional,
            separate_tx=separate_tx,
            lock_mode=lock,
            hazard_level=hazard,
            retry_on_lock_timeout=retry,
        )


class _TableOp(_BaseOp):
    __slots__ = ()
    table: str

    @property
    def target_table(self) -> str | None:
        return self.table

    def _bare_table(self) -> str:
        return self.table.rsplit(".", 1)[-1]

    def _two_phase(
        self,
        schema: str,
        cname: str,
        add_ddl: RustCompiledDdl,
        add_desc: str,
        val_desc: str,
        *,
        lock: LockMode,
    ) -> tuple[MigrationStep, MigrationStep]:
        return (
            self._step(add_ddl, add_desc, lock=lock, hazard=HazardLevel.LOCK_SENSITIVE, retry=True),
            self._step(
                RustCompiledDdl.validate_constraint(schema, self._bare_table(), cname),
                val_desc,
                op_kind="validate_constraint",
                separate_tx=True,
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
            ),
        )


class _ColumnOp(_TableOp):
    __slots__ = ()
    column: str

    def _update_col(
        self, snapshot: SchemaSnapshot, fn: Callable[[ColumnSnapshot], ColumnSnapshot]
    ) -> SchemaSnapshot:
        return update_column(snapshot, self.table, self.column, self.op_kind, fn)


def index_function_ddls(tbl: TableSnapshot) -> list[RustCompiledDdl]:
    exprs = [e for idx in tbl.indexes for e in idx.exprs if e]
    if not exprs:
        return []
    fn_ddls: list[RustCompiledDdl] = []
    seen_fns: set[str] = set()
    reg = registered_functions()
    for expr in exprs:
        for qname, fn in reg.items():
            if qname not in seen_fns and f"{qname}(" in expr:
                seen_fns.add(qname)
                fn_ddls.extend(create_extension_ddl(ext, EXTENSION_SCHEMA) for ext in fn.extensions)
                fn_ddls.extend(fn.to_ddl())
    return fn_ddls
