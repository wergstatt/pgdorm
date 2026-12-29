"""Shared base helpers, dependency keys, ref validators, and DDL spec builders for MigrationOps."""

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import ClassVar, NoReturn, Protocol, runtime_checkable

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    CreateIndexDdlSpec,
    DdlAction,
    IndexSnapshot,
    MigrationHazard,
    MigrationStep,
    OperationDependency,
    PlanOp,
    SchemaSnapshot,
    StepAction,
    TableSnapshot,
)
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode, PartitionStrategy
from pgdorm.model import ColBase, JsonValue, PartitionBounds, Role, Table, TableInfo, TypeTable
from pgdorm.query._internal import CompiledDdl

_PG_MAX_IDENT_BYTES = 63

_IDENT_TOKEN_RE = re.compile(r'"([^"]+)"|\b([a-zA-Z_][a-zA-Z0-9_]*)\b')

_VOLATILE_DEFAULT_PATTERNS: tuple[str, ...] = (
    "clock_timestamp(",
    "random(",
    "gen_random_uuid(",
    "uuidv4(",
    "uuidv7(",
    "nextval(",
    "txid_current(",
    "pg_current_xact_id(",
    "timeofday(",
    "statement_timestamp(",
)

_PG_SQL_KEYWORDS: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "not",
        "is",
        "null",
        "true",
        "false",
        "in",
        "like",
        "ilike",
        "between",
        "case",
        "when",
        "then",
        "else",
        "end",
        "cast",
        "as",
        "from",
        "select",
        "where",
        "exists",
        "any",
        "all",
        "some",
        "coalesce",
        "nullif",
        "lower",
        "upper",
        "length",
        "current_user",
        "current_setting",
        "now",
        "current_timestamp",
        "current_date",
        "text",
        "integer",
        "bigint",
        "boolean",
        "numeric",
        "uuid",
        "date",
        "timestamp",
        "timestamptz",
        "jsonb",
        "json",
    }
)


def _step_sql_char(
    expr: str, idx: int, quote: str | None, depth: int, label: str
) -> tuple[int, str | None, int]:
    ch = expr[idx]
    if quote is not None:
        if ch == quote and idx + 1 < len(expr) and expr[idx + 1] == quote:
            return idx + 2, quote, depth
        return idx + 1, None if ch == quote else quote, depth
    if ch in ("'", '"'):
        return idx + 1, ch, depth
    if ch == "(":
        return idx + 1, None, depth + 1
    if ch == ")":
        if depth <= 0:
            raise ValueError(f"Invalid {label} expression (unbalanced parentheses): {expr!r}")
        return idx + 1, None, depth - 1
    if ch == ";":
        raise ValueError(f"Invalid {label} expression (forbidden semicolon): {expr!r}")
    return idx + 1, None, depth


def validate_sql_fragment(expr: str, *, label: str) -> str:
    """Validate balanced quotes/parens and reject NUL/semicolon injection tokens."""
    if "\x00" in expr:
        raise ValueError(f"Invalid {label} expression: NUL byte not allowed")
    depth = 0
    quote: str | None = None
    i = 0
    n = len(expr)
    while i < n:
        i, quote, depth = _step_sql_char(expr, i, quote, depth, label)
    if quote is not None or depth != 0:
        raise ValueError(f"Invalid {label} expression (unclosed quote or parens): {expr!r}")
    return expr


def check_ident_length(name: str, *, table: str | None = None) -> tuple[MigrationHazard, ...]:
    """Return an `identifier_too_long` hazard if `name` exceeds PostgreSQL's 63-byte limit."""
    if len(name.encode("utf-8")) > _PG_MAX_IDENT_BYTES:
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="identifier_too_long",
                message=f"Identifier '{name}' exceeds PostgreSQL's 63-byte limit",
                table=table,
            ),
        )
    return ()


def is_volatile_default(default_sql: str | None) -> bool:
    """Return True if a column DEFAULT expression invokes a volatile function."""
    if not default_sql:
        return False
    low = default_sql.lower()
    return any(tok in low for tok in _VOLATILE_DEFAULT_PATTERNS)


def extract_referenced_cols(
    expr_sql: str | None,
    known_cols: set[str] | frozenset[str] | None = None,
) -> set[str]:
    """Extract candidate column names referenced in a SQL expression."""
    if not expr_sql:
        return set()
    cleaned = re.sub(r"'(?:''|[^'])*'", " ", expr_sql)
    found: set[str] = set()
    for m in _IDENT_TOKEN_RE.finditer(cleaned):
        ident = m.group(1) or m.group(2)
        if known_cols:
            if ident in known_cols:
                found.add(ident)
        elif ident.lower() not in _PG_SQL_KEYWORDS:
            found.add(ident)
    return found


def _is_safe_varchar_widening(old_n: str, new_n: str) -> bool:
    m_old = re.match(r"^character varying\((\d+)\)$", old_n)
    if not m_old:
        return False
    if new_n in ("text", "character varying"):
        return True
    m_new = re.match(r"^character varying\((\d+)\)$", new_n)
    return bool(m_new and int(m_new.group(1)) >= int(m_old.group(1)))


def _is_safe_numeric_widening(old_n: str, new_n: str) -> bool:
    m_old = re.match(r"^numeric\((\d+),(\d+)\)$", old_n)
    if not m_old:
        return False
    if new_n == "numeric":
        return True
    m_new = re.match(r"^numeric\((\d+),(\d+)\)$", new_n)
    return bool(
        m_new
        and int(m_new.group(2)) == int(m_old.group(2))
        and int(m_new.group(1)) >= int(m_old.group(1))
    )


def is_safe_type_widening(old_type: str | None, new_type: str) -> bool:
    """Return True when PG can perform `ALTER COLUMN TYPE` without a full table rewrite."""
    if old_type is None:
        return False
    from pgdorm.migrate._catalog import normalize_pg_type  # noqa: PLC0415

    old_n = normalize_pg_type(old_type)
    new_n = normalize_pg_type(new_type)
    if old_n == new_n or (old_n == "character varying" and new_n == "text"):
        return True
    return _is_safe_varchar_widening(old_n, new_n) or _is_safe_numeric_widening(old_n, new_n)


def non_ident_hazards(hazards: Iterable[MigrationHazard]) -> list[MigrationHazard]:
    return [h for h in hazards if h.code != "identifier_too_long"]


@runtime_checkable
class _BoundsToSql(Protocol):
    def to_sql(self, *, expected_strategy: object = None) -> object: ...


@runtime_checkable
class _HasBoundsKind(Protocol):
    kind: str


@runtime_checkable
class _HasIsDefault(Protocol):
    is_default: bool


class _ColLike(Protocol):
    @property
    def name(self) -> str: ...


type TableRef = type[Table | TypeTable] | str

type ColRef = str | _ColLike

type RoleRef = str | Role

_OPCLASS_VALID_RE = re.compile(
    r'^(?:(?:"[^"]+"|[a-z_][a-z0-9_]*)\.)?(?:"[^"]+"|[a-z_][a-z0-9_]*)$', re.IGNORECASE
)


_EMPTY_KNOWN_COLS: Mapping[str, set[str]] = {}


@dataclass(frozen=True, kw_only=True, slots=True)
class OpContext:
    """Resolved compilation and dependency context passed to `MigrationOp` hooks."""

    op_kind: str
    default_schema: str
    schema: str
    table: str = ""
    table_ref: str | None = None
    target_schema: str | None = None
    online: bool = True
    is_new_table: bool = False
    current: SchemaSnapshot | None = None
    target: SchemaSnapshot | None = None
    known_cols_by_table: Mapping[str, set[str]] = field(default_factory=lambda: _EMPTY_KNOWN_COLS)

    def known_cols(self) -> set[str]:
        return known_cols_for(self.known_cols_by_table, self.schema, self.table)

    def step(
        self,
        action: CompiledDdl | StepAction,
        description: str,
        *,
        op_kind: str | None = None,
        lock_mode: LockMode = LockMode.ACCESS_EXCLUSIVE,
        hazard_level: HazardLevel = HazardLevel.SAFE,
        transactional: bool = True,
        retry_on_lock_timeout: bool = True,
        idempotent_if_exists: bool = False,
    ) -> MigrationStep:
        step_action: StepAction = (
            DdlAction(ddl=action) if isinstance(action, CompiledDdl) else action
        )
        return MigrationStep(
            op_kind=self.op_kind if op_kind is None else op_kind,
            description=description,
            action=step_action,
            lock_mode=lock_mode,
            hazard_level=hazard_level,
            transactional=transactional,
            retry_on_lock_timeout=retry_on_lock_timeout,
            idempotent_if_exists=idempotent_if_exists,
            target_table=self.table_ref,
            target_schema=self.target_schema,
        )

    def separate_step(
        self,
        action: CompiledDdl | StepAction,
        description: str,
        *,
        op_kind: str | None = None,
        lock_mode: LockMode = LockMode.SHARE_UPDATE_EXCLUSIVE,
        hazard_level: HazardLevel = HazardLevel.SAFE,
        retry_on_lock_timeout: bool = False,
    ) -> MigrationStep:
        return replace(
            self.step(
                action,
                description,
                op_kind=op_kind,
                lock_mode=lock_mode,
                hazard_level=hazard_level,
                retry_on_lock_timeout=retry_on_lock_timeout,
            ),
            separate_tx=True,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _OpBase:
    """Shared base implementing the `PlanOp` protocol via `OpContext` and safe defaults."""

    op_kind: ClassVar[str]

    def _explicit_schema(self) -> str | None:
        return None

    def _resolve_target(
        self,
        default_schema: str,
        current: SchemaSnapshot | None,
        target: SchemaSnapshot | None,
    ) -> tuple[str, str, str | None, str | None]:
        sch = self._explicit_schema() or default_schema
        return sch, "", None, sch

    def _make_ctx(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
        known_cols_by_table: Mapping[str, set[str]] = _EMPTY_KNOWN_COLS,
    ) -> OpContext:
        sch, bare, tref, target_sch = self._resolve_target(default_schema, current, target)
        return OpContext(
            op_kind=self.op_kind,
            default_schema=default_schema,
            schema=sch,
            table=bare,
            table_ref=tref,
            target_schema=target_sch,
            online=online,
            is_new_table=is_new_table,
            current=current,
            target=target,
            known_cols_by_table=known_cols_by_table,
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return self._provides(self._make_ctx(default_schema, current=current))

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return self._requires(
            self._make_ctx(default_schema, known_cols_by_table=known_cols_by_table)
        )

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        ctx = self._make_ctx(
            default_schema,
            online=online,
            is_new_table=is_new_table,
            current=current,
            target=target,
        )
        return tuple(self.steps(ctx))

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset()

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        raise NotImplementedError


@dataclass(frozen=True, kw_only=True, slots=True)
class _TableOp(_OpBase):
    """Base for table-scoped migration operations (`table: str` + target resolution)."""

    table: str

    def _resolve_target(
        self,
        default_schema: str,
        current: SchemaSnapshot | None,
        target: SchemaSnapshot | None,
    ) -> tuple[str, str, str | None, str | None]:
        sch, bare = resolve_op_target(
            self.table,
            default_schema,
            explicit_schema=self._explicit_schema(),
            current=current,
            target=target,
        )
        return sch, bare, self.table, sch

    @property
    def target_table(self) -> str:
        sch = self._explicit_schema()
        if sch and "." not in self.table:
            return f"{sch}.{self.table}"
        return self.table

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("table", ctx.schema, ctx.table)})


def _check_bounds_strategy(bounds: object, strategy: object) -> None:
    if strategy is None or not isinstance(bounds, _HasBoundsKind):
        return
    p_val = str(strategy.value if isinstance(strategy, Enum) else strategy).lower()
    b_val = str(bounds.kind).lower()
    if p_val != b_val:
        raise ValueError(
            f"Partition bounds strategy {b_val!r} does not match parent table strategy {p_val!r}"
        )


def _is_default_bounds(bounds: object) -> bool:
    return (isinstance(bounds, _HasIsDefault) and bounds.is_default) or (
        isinstance(bounds, _HasBoundsKind) and bounds.kind == "default"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSpec:
    """Declarative child partition specification for `CreatePartitions`."""

    name: str
    for_values: str | None = None
    is_default: bool = False

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("PartitionSpec requires a non-empty partition `name`")
        if self.is_default and self.for_values is not None:
            raise ValueError("Default PartitionSpec cannot also specify `for_values`")
        if not self.is_default and not (self.for_values and self.for_values.strip()):
            raise ValueError(
                "PartitionSpec requires non-empty `for_values` unless `is_default=True`"
            )

    def to_dict(self) -> dict[str, JsonValue]:
        out: dict[str, JsonValue] = {"name": self.name}
        if self.is_default:
            out.update({"is_default": True})
        if self.for_values is not None:
            out.update({"for_values": self.for_values})
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> PartitionSpec:
        raw_name = data.get("name")
        if raw_name is None:
            raise KeyError("name")
        raw_fv = data.get("for_values")
        return cls(
            name=str(raw_name),
            for_values=None if raw_fv is None else str(raw_fv),
            is_default=bool(data.get("is_default", False)),
        )

    @classmethod
    def from_bounds(
        cls,
        name: str,
        bounds: PartitionBounds,
        *,
        strategy: PartitionStrategy | str | None = None,
    ) -> PartitionSpec:
        if not isinstance(bounds, _BoundsToSql):
            raise TypeError(
                f"PartitionSpec.from_bounds expected PartitionBounds, got {type(bounds).__name__}"
            )
        if _is_default_bounds(bounds):
            return cls(name=name, is_default=True)
        _check_bounds_strategy(bounds, strategy)
        raw = bounds.to_sql(expected_strategy=strategy)
        sql = str(raw[0]) if isinstance(raw, tuple) else str(raw)
        if sql.strip().upper() == "DEFAULT":
            return cls(name=name, is_default=True)
        return cls(name=name, for_values=sql.strip().removeprefix("FOR VALUES "))


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnDdlSpec:
    """Typed column descriptor consumed by `CompiledDdl` builders."""

    name: str
    pg_type: str
    nullable: bool = False
    primary_key: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr_sql: str | None = None
    generated_mode: str = "virtual"
    not_null_name: str | None = None
    collation: str | None = None
    comment: str | None = None


def col_spec(col: ColumnSnapshot) -> ColumnDdlSpec:
    """Convert a `ColumnSnapshot` into a `ColumnDdlSpec` for DDL compilation."""
    return ColumnDdlSpec(
        name=col.name,
        pg_type=col.pg_type,
        nullable=col.nullable,
        primary_key=col.primary_key,
        identity=col.identity,
        default_sql=col.default_sql,
        generated_expr_sql=col.generated_expr,
        generated_mode="stored" if col.generated_stored else "virtual",
        not_null_name=col.not_null_constraint,
        collation=col.collation,
        comment=col.comment,
    )


def index_ddl_spec(
    schema: str,
    table: str,
    index: IndexSnapshot,
    *,
    concurrently: bool = False,
    if_not_exists: bool = True,
    only: bool = False,
) -> CreateIndexDdlSpec:
    """Build a `CreateIndexDdlSpec` from an `IndexSnapshot`."""
    for opc in index.opclasses:
        if opc is not None and not _OPCLASS_VALID_RE.match(opc):
            raise ValueError(f"Invalid index opclass: {opc!r}")
    if index.where_sql is not None:
        validate_sql_fragment(index.where_sql, label="INDEX WHERE")
    return CreateIndexDdlSpec(
        schema=schema,
        table=table,
        name=index.name,
        columns=index.columns,
        unique=index.unique,
        concurrently=concurrently,
        if_not_exists=if_not_exists,
        using=str(index.using.value) if hasattr(index.using, "value") else str(index.using),
        where_sql=index.where_sql,
        nulls_not_distinct=index.nulls_not_distinct,
        column_orders=tuple(o.value for o in index.column_orders),
        opclasses=index.opclasses,
        exprs=index.exprs,
        include=index.include,
        storage_params=index.storage_params,
        only=only,
    )


def _raise_schema_lint(message: str) -> NoReturn:
    from pgdorm.model import SchemaLintError  # noqa: PLC0415

    raise SchemaLintError(message)


def resolve_table_ref(ref: object) -> str:
    """Resolve a `Table` / `TypeTable` subclass or string into a canonical table reference."""
    if isinstance(ref, str):
        clean = ref.strip()
        if not clean:
            raise ValueError("Table name must be non-empty")
        return clean
    if (
        isinstance(ref, type)
        and ref not in (Table, TypeTable)
        and (meta := TableInfo.try_of(ref)) is not None
    ):
        if meta.abstract:
            _raise_schema_lint(
                f"Cannot reference abstract Table '{ref.__name__}' in a migration operation"
            )
        if not meta.table:
            raise TypeError(f"Expected a pg.Table or pg.TypeTable subclass or str, got {ref!r}")
        return f"{meta.schema}.{meta.table}" if meta.schema else meta.table
    raise TypeError(
        f"Expected a pg.Table or pg.TypeTable subclass or str, got {type(ref).__name__}"
    )


def _check_col_owner(table_ref: str, owner: type) -> None:
    meta = TableInfo.try_of(owner)
    owner_tbl = meta.table if meta is not None else None
    owner_sch = meta.schema if meta is not None else None
    t_sch, t_name = split_table_schema(table_ref)
    if owner_tbl != t_name:
        _raise_schema_lint(
            f"Column from '{owner_tbl}' does not belong to target table '{table_ref}'"
        )
    if t_sch is not None:
        if owner_sch is not None and owner_sch != t_sch:
            _raise_schema_lint(
                f"Column from '{owner_sch}.{owner_tbl}' does not belong to "
                f"target table '{table_ref}'"
            )
        if owner_sch is None and t_sch != "public":
            _raise_schema_lint(
                f"Column from '{owner_tbl}' does not belong to target table '{table_ref}'"
            )


def resolve_col_ref(col: object, *, table_ref: str | None = None) -> str:
    """Resolve a `Col` descriptor or string into a column name, verifying table ownership."""
    if isinstance(col, str):
        clean = col.strip()
        if not clean:
            raise ValueError("Column name must be non-empty")
        return clean
    if isinstance(col, ColBase) and col.name and col.owner is not None:
        if table_ref is not None:
            _check_col_owner(table_ref, col.owner)
        return col.name
    raise TypeError(f"Expected a pg.Col or str, got {type(col).__name__}")


def resolve_role_ref(role: object, *, allow_public: bool = True) -> str:
    """Resolve a `pg.Role` or string into a normalized role name."""
    if isinstance(role, str):
        clean = role.strip()
    elif isinstance(role, Role):
        clean = role.name.strip()
    else:
        raise TypeError(f"Expected a pg.Role or str, got {type(role).__name__}")
    if not clean or "\x00" in clean:
        raise ValueError("Expected non-empty role name")
    if clean.upper() == "PUBLIC":
        if not allow_public:
            raise ValueError("Cannot use built-in pseudo-role PUBLIC here")
        return "PUBLIC"
    return clean


def split_table_schema(table_ref: str) -> tuple[str | None, str]:
    """Split an optional `schema.table` reference into `(schema_or_none, bare_table)`."""
    if "." in table_ref:
        sch, name = table_ref.split(".", 1)
        return sch.strip(), name.strip()
    return None, table_ref.strip()


def resolve_op_target(
    table_ref: str,
    default_schema: str,
    *,
    explicit_schema: str | None = None,
    current: SchemaSnapshot | None = None,
    target: SchemaSnapshot | None = None,
) -> tuple[str, str]:
    """Resolve `(schema, bare_table)` using explicit schema, qualified ref, or snapshots."""
    ref_schema, bare = split_table_schema(table_ref)
    if explicit_schema:
        return explicit_schema, bare
    if ref_schema:
        return ref_schema, bare
    for snap in (target, current):
        if snap is None:
            continue
        tbl = snap.tables.get(table_ref) or snap.tables.get(bare)
        if tbl is not None and tbl.schema:
            return tbl.schema, tbl.name
    return default_schema, bare


def lookup_table_snapshot(
    snap: SchemaSnapshot | None,
    schema: str,
    table: str,
) -> TableSnapshot | None:
    """Find a `TableSnapshot` in `snap` by qualified or bare table key."""
    if snap is None:
        return None
    qual = f"{schema}.{table}"
    if qual in snap.tables:
        return snap.tables[qual]
    tbl = snap.tables.get(table)
    if tbl is not None and (not tbl.schema or tbl.schema == schema):
        return tbl
    return None


def dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = DependencyState.PRESENT,
) -> OperationDependency:
    """Concise constructor for `OperationDependency`."""
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


def normalize_migration_ops(ops: Sequence[PlanOp]) -> tuple[PlanOp, ...]:
    """Validate and normalize a flat tuple of `MigrationOp` objects for `apply_ddl`."""
    for item in ops:
        if not hasattr(item, "op_kind") or not hasattr(item, "compile_steps"):
            raise TypeError(f"apply_ddl() expects MigrationOp instances, got {type(item).__name__}")
    return tuple(ops)


def format_ident(name: str) -> str:
    """Quote a PostgreSQL identifier when needed."""
    from pgdorm.migrate._catalog import PG_KEYWORDS  # noqa: PLC0415

    if re.match(r"^[a-z_][a-z0-9_]*$", name) and name not in PG_KEYWORDS:
        return name
    return '"' + name.replace('"', '""') + '"'


def qual_table(schema: str | None, table: str) -> str:
    """Format a schema-qualified table identifier."""
    return f"{format_ident(schema)}.{format_ident(table)}" if schema else format_ident(table)


def ddl_obj(sql: str, *, requires_pg19: bool = False) -> CompiledDdl:
    """Construct a `CompiledDdl` object using `pgdorm.query._internal`."""
    return CompiledDdl(sql=sql, requires_pg19=requires_pg19)


def known_cols_for(
    known_cols_by_table: Mapping[str, set[str]], schema: str, table: str
) -> set[str]:
    return known_cols_by_table.get(f"{schema}.{table}") or known_cols_by_table.get(table) or set()


def set_fields(obj: object, /, **fields: object) -> None:
    """Assign normalized fields on a frozen dataclass during `__init__`."""
    for name, val in fields.items():
        object.__setattr__(obj, name, val)


__all__ = [
    "ColRef",
    "ColumnDdlSpec",
    "OpContext",
    "OperationDependency",
    "PartitionSpec",
    "PlanOp",
    "RoleRef",
    "TableRef",
    "_OpBase",
    "_TableOp",
    "check_ident_length",
    "col_spec",
    "ddl_obj",
    "dep",
    "extract_referenced_cols",
    "format_ident",
    "index_ddl_spec",
    "is_safe_type_widening",
    "is_volatile_default",
    "known_cols_for",
    "lookup_table_snapshot",
    "non_ident_hazards",
    "normalize_migration_ops",
    "qual_table",
    "resolve_col_ref",
    "resolve_op_target",
    "resolve_role_ref",
    "resolve_table_ref",
    "split_table_schema",
    "validate_sql_fragment",
]
