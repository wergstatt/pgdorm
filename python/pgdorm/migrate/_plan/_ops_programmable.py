"""First-class view, materialized view, function, and trigger `MigrationOp`s."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    FunctionSnapshot,
    HazardLevel,
    IrreversibleMigrationError,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
    normalize_pg_type,
    sql_body_sha256,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _BaseOp,
    dep,
    dep_absent,
)
from pgdorm.migrate._plan._serde import req_bool, req_str, req_str_default
from pgdorm.model import JsonValue

_SQL_SKIP_BASE = (
    r"--[^\n]*|/\*(?:[^*]|\*(?!/))*\*/|'(?:''|[^'])*'"
    r'|"(?:""|[^"])*"|(\$[A-Za-z0-9_]*\$).*?\1|;'
)
_SQL_SKIP_RE = re.compile(_SQL_SKIP_BASE, re.DOTALL)
_FUNC_SKIP_RE = re.compile(
    rf"\bBEGIN\s+ATOMIC\b.*?\bEND\b|{_SQL_SKIP_BASE}", re.DOTALL | re.IGNORECASE
)
_LEAD_COMMENT_RE = re.compile(r"^(?:\s|--[^\n]*(?:\n|$)|/\*(?:[^*]|\*(?!/))*\*/)+")
_QUERY_BODY_RE = re.compile(r"^(?:SELECT|WITH|VALUES|TABLE)\b", re.IGNORECASE)
_CREATE_VIEW_RE = re.compile(
    r"^CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?VIEW\b", re.IGNORECASE
)
_CREATE_MATVIEW_RE = re.compile(r"^CREATE\s+MATERIALIZED\s+VIEW\b", re.IGNORECASE)
_CREATE_FUNC_RE = re.compile(
    r"^CREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)\b", re.IGNORECASE
)
_CREATE_TRIGGER_RE = re.compile(
    r"^CREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\b", re.IGNORECASE
)
_PLAIN_CREATE_TRIGGER_RE = re.compile(r"^(CREATE)(\s+TRIGGER\b)", re.IGNORECASE)
_CONSTRAINT_TRIGGER_RE = re.compile(r"^CREATE\s+CONSTRAINT\s+TRIGGER\b", re.IGNORECASE)
_ARG_MODES = frozenset({"in", "inout", "out", "variadic"})
_MULTI_WORD_TYPE_PREFIXES = (
    "double precision",
    "character varying",
    "bit varying",
    "timestamp ",
    "timestamp(",
    "time ",
    "time(",
)


def _split_top_level_sql(sql: str, *, allow_atomic: bool = False) -> list[str]:
    scanner = _FUNC_SKIP_RE if allow_atomic else _SQL_SKIP_RE
    stmts: list[str] = []
    start = 0
    for m in scanner.finditer(sql):
        if m.group(0) == ";":
            if part := sql[start : m.start()].strip():
                stmts.append(part)
            start = m.end()
    if tail := sql[start:].strip():
        stmts.append(tail)
    return stmts


def _validate_ddl(
    definition: str,
    pattern: re.Pattern[str],
    label: str,
    *,
    allow_query: bool = False,
    allow_atomic: bool = False,
) -> tuple[str, bool]:
    """Validate `definition` is a single matching DDL (or view query body) statement."""
    stmts = _split_top_level_sql(definition, allow_atomic=allow_atomic)
    if len(stmts) != 1:
        raise ValueError(f"{label} requires a single DDL statement, got {len(stmts)}.")
    stmt = stmts[0]
    head = _LEAD_COMMENT_RE.sub("", stmt)
    if allow_query and _QUERY_BODY_RE.match(head):
        return stmt, True
    if pattern.match(head):
        return stmt, False
    raise ValueError(f"{label} rejected non-matching SQL statement: {head[:60]!r}")


def _upsert[T: ViewSnapshot | FunctionSnapshot | TriggerSnapshot](
    items: tuple[T, ...], item: T
) -> tuple[T, ...]:
    kept = [x for x in items if x.key != item.key]
    kept.append(item)
    return tuple(sorted(kept, key=lambda x: x.key))


def _norm_args(identity_args: str) -> str:
    return " ".join(identity_args.strip().lower().split())


def _split_arg_list(identity_args: str) -> list[str]:
    parts: list[str] = []
    depth, start = 0, 0
    for idx, ch in enumerate(identity_args):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            if chunk := identity_args[start:idx].strip():
                parts.append(chunk)
            start = idx + 1
    if tail := identity_args[start:].strip():
        parts.append(tail)
    return parts


def _canon_one_arg(raw_arg: str) -> str:
    tokens = raw_arg.strip().split()
    variadic = False
    if tokens and tokens[0].lower() in _ARG_MODES:
        variadic = tokens[0].lower() == "variadic"
        tokens = tokens[1:]
    joined = " ".join(tokens)
    if (
        len(tokens) >= 2
        and "(" not in tokens[0]
        and "[" not in tokens[0]
        and not joined.lower().startswith(_MULTI_WORD_TYPE_PREFIXES)
    ):
        joined = " ".join(tokens[1:])
    norm_ty = normalize_pg_type(joined)
    return f"variadic {norm_ty}" if variadic else norm_ty


def _canon_identity_args(identity_args: str) -> str:
    return ", ".join(_canon_one_arg(p) for p in _split_arg_list(identity_args))


def _fn_sig(schema: str, name: str, identity_args: str) -> tuple[str, str, str]:
    return (schema, name, _canon_identity_args(identity_args))


def _find_function(
    before: SchemaSnapshot, schema: str, name: str, identity_args: str
) -> FunctionSnapshot | None:
    target = _fn_sig(schema, name, identity_args)
    return next(
        (fn for fn in before.functions if _fn_sig(fn.schema, fn.name, fn.identity_args) == target),
        None,
    )


def _as_create_or_replace_trigger(stmt: str) -> str:
    lead = _LEAD_COMMENT_RE.match(stmt)
    prefix_len = lead.end() if lead is not None else 0
    head = stmt[prefix_len:]
    if _PLAIN_CREATE_TRIGGER_RE.match(head):
        return stmt[:prefix_len] + _PLAIN_CREATE_TRIGGER_RE.sub(r"\1 OR REPLACE\2", head, count=1)
    return stmt


def _find_view(
    before: SchemaSnapshot, schema: str, name: str, *, materialized: bool
) -> ViewSnapshot | None:
    return next(
        (v for v in before.views if v.key == (schema, name) and v.materialized is materialized),
        None,
    )


def _require_prev_def[T: ViewSnapshot | FunctionSnapshot | TriggerSnapshot](
    prev: T | None, op_kind: str, label: str
) -> T:
    if prev is None or not prev.definition:
        raise IrreversibleMigrationError(
            f"Cannot reverse {op_kind!r} for {label}: previous definition missing in snapshot."
        )
    return prev


def _drop_hazard(
    code: str, message: str, suggestion: str, *, table: str | None = None
) -> tuple[MigrationHazard, ...]:
    return (
        MigrationHazard(
            level=HazardLevel.DESTRUCTIVE,
            code=code,
            table=table,
            message=message,
            suggestion=suggestion,
        ),
    )


class _SchemaObjOp(_BaseOp):
    __slots__ = ()
    schema: str
    name: str

    def _schema_req(self) -> frozenset[OperationDependency]:
        return (
            frozenset({dep("schema", self.schema, "")}) if self.schema != "public" else frozenset()
        )


class _CreateObjOp(_SchemaObjOp):
    __slots__ = ()
    definition: str
    body_sha256: str

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return self._schema_req()


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateOrReplaceView(_CreateObjOp):
    op_kind: ClassVar[str] = "create_or_replace_view"
    schema: str
    name: str
    definition: str
    body_sha256: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreateOrReplaceView:
        return cls(
            schema=req_str(data, "schema"),
            name=req_str(data, "name"),
            definition=req_str(data, "definition"),
            body_sha256=req_str_default(data, "body_sha256", default=""),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        v = ViewSnapshot(
            schema=self.schema,
            name=self.name,
            definition=self.definition,
            materialized=False,
            body_sha256=self.body_sha256,
        )
        return replace(snapshot, views=_upsert(snapshot.views, v))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep("view", self.schema, "", self.name)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        stmt, is_q = _validate_ddl(
            self.definition, _CREATE_VIEW_RE, "CreateOrReplaceView", allow_query=True
        )
        ddl = (
            RustCompiledDdl.create_view(self.schema, self.name, stmt, or_replace=True)
            if is_q
            else RustCompiledDdl.legacy_routine(stmt)
        )
        return (
            self._step(
                ddl, f"Create or replace view {self.schema}.{self.name}", lock=LockMode.NONE
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateOrReplaceView | DropView]:
        prev = _find_view(before, self.schema, self.name, materialized=False)
        if prev is None:
            return (DropView(schema=self.schema, name=self.name, if_exists=True, cascade=False),)
        prev = _require_prev_def(prev, self.op_kind, f"view {self.schema}.{self.name}")
        return (
            CreateOrReplaceView(
                schema=prev.schema,
                name=prev.name,
                definition=prev.definition,
                body_sha256=prev.body_sha256,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropView(_SchemaObjOp):
    op_kind: ClassVar[str] = "drop_view"
    schema: str
    name: str
    if_exists: bool = True
    cascade: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropView:
        return cls(
            schema=req_str(data, "schema"),
            name=req_str(data, "name"),
            if_exists=req_bool(data, "if_exists", default=True),
            cascade=req_bool(data, "cascade", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return replace(
            snapshot, views=tuple(v for v in snapshot.views if v.key != (self.schema, self.name))
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return _drop_hazard(
            "drop_view",
            f"Dropping view '{self.schema}.{self.name}'.",
            "Pass allow_destructive=True if dropping this view is intentional.",
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep_absent("view", self.schema, "", self.name)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        ddl = RustCompiledDdl.drop_view(
            self.schema, self.name, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            self._step(
                ddl,
                f"Drop view {self.schema}.{self.name}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.DESTRUCTIVE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateOrReplaceView]:
        if self.cascade:
            raise IrreversibleMigrationError(
                f"Cannot reverse 'drop_view' CASCADE on {self.schema}.{self.name}."
            )
        prev = _require_prev_def(
            _find_view(before, self.schema, self.name, materialized=False),
            self.op_kind,
            f"view {self.schema}.{self.name}",
        )
        return (
            CreateOrReplaceView(
                schema=prev.schema,
                name=prev.name,
                definition=prev.definition,
                body_sha256=prev.body_sha256,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateMaterializedView(_CreateObjOp):
    op_kind: ClassVar[str] = "create_materialized_view"
    schema: str
    name: str
    definition: str
    with_data: bool = True
    if_not_exists: bool = False
    body_sha256: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreateMaterializedView:
        return cls(
            schema=req_str(data, "schema"),
            name=req_str(data, "name"),
            definition=req_str(data, "definition"),
            with_data=req_bool(data, "with_data", default=True),
            if_not_exists=req_bool(data, "if_not_exists", default=False),
            body_sha256=req_str_default(data, "body_sha256", default=""),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        v = ViewSnapshot(
            schema=self.schema,
            name=self.name,
            definition=self.definition,
            materialized=True,
            body_sha256=self.body_sha256,
        )
        return replace(snapshot, views=_upsert(snapshot.views, v))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep("view", self.schema, "", self.name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return self._schema_req() | {dep_absent("view", self.schema, "", self.name)}

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        stmt, is_q = _validate_ddl(
            self.definition, _CREATE_MATVIEW_RE, "CreateMaterializedView", allow_query=True
        )
        ddl = (
            RustCompiledDdl.create_materialized_view(
                self.schema,
                self.name,
                stmt,
                with_data=self.with_data,
                if_not_exists=self.if_not_exists,
            )
            if is_q
            else RustCompiledDdl.legacy_routine(stmt)
        )
        return (
            self._step(
                ddl, f"Create materialized view {self.schema}.{self.name}", lock=LockMode.SHARE
            ),
        )

    def reverse(
        self, before: SchemaSnapshot
    ) -> tuple[DropMaterializedView | CreateMaterializedView, ...]:
        prev = _find_view(before, self.schema, self.name, materialized=True)
        drop = DropMaterializedView(
            schema=self.schema, name=self.name, if_exists=True, cascade=False
        )
        if prev is None:
            return (drop,)
        prev = _require_prev_def(prev, self.op_kind, f"materialized view {self.schema}.{self.name}")
        return (
            drop,
            CreateMaterializedView(
                schema=prev.schema,
                name=prev.name,
                definition=prev.definition,
                with_data=self.with_data,
                body_sha256=prev.body_sha256,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropMaterializedView(_SchemaObjOp):
    op_kind: ClassVar[str] = "drop_materialized_view"
    schema: str
    name: str
    if_exists: bool = True
    cascade: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropMaterializedView:
        return cls(
            schema=req_str(data, "schema"),
            name=req_str(data, "name"),
            if_exists=req_bool(data, "if_exists", default=True),
            cascade=req_bool(data, "cascade", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return replace(
            snapshot, views=tuple(v for v in snapshot.views if v.key != (self.schema, self.name))
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return _drop_hazard(
            "drop_materialized_view",
            f"Dropping materialized view '{self.schema}.{self.name}'.",
            "Pass allow_destructive=True if dropping this matview is intentional.",
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep_absent("view", self.schema, "", self.name)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        ddl = RustCompiledDdl.drop_materialized_view(
            self.schema, self.name, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            self._step(
                ddl,
                f"Drop materialized view {self.schema}.{self.name}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.DESTRUCTIVE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateMaterializedView]:
        if self.cascade:
            raise IrreversibleMigrationError(
                f"Cannot reverse 'drop_materialized_view' CASCADE on {self.schema}.{self.name}."
            )
        prev = _require_prev_def(
            _find_view(before, self.schema, self.name, materialized=True),
            self.op_kind,
            f"materialized view {self.schema}.{self.name}",
        )
        return (
            CreateMaterializedView(
                schema=prev.schema,
                name=prev.name,
                definition=prev.definition,
                with_data=True,
                body_sha256=prev.body_sha256,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateOrReplaceFunction(_CreateObjOp):
    op_kind: ClassVar[str] = "create_or_replace_function"
    schema: str
    name: str
    identity_args: str = ""
    definition: str
    body_sha256: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreateOrReplaceFunction:
        return cls(
            schema=req_str(data, "schema"),
            name=req_str(data, "name"),
            identity_args=req_str_default(data, "identity_args", default=""),
            definition=req_str(data, "definition"),
            body_sha256=req_str_default(data, "body_sha256", default=""),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        fn = FunctionSnapshot(
            schema=self.schema,
            name=self.name,
            identity_args=self.identity_args,
            definition=self.definition,
            body_sha256=self.body_sha256,
        )
        sig = _fn_sig(self.schema, self.name, self.identity_args)
        kept = [f for f in snapshot.functions if _fn_sig(f.schema, f.name, f.identity_args) != sig]
        kept.append(fn)
        return replace(snapshot, functions=tuple(sorted(kept, key=lambda x: x.key)))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset(
            {dep("function", self.schema, "", f"{self.name}({_norm_args(self.identity_args)})")}
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        stmt, _ = _validate_ddl(
            self.definition, _CREATE_FUNC_RE, "CreateOrReplaceFunction", allow_atomic=True
        )
        return (
            self._step(
                RustCompiledDdl.legacy_routine(stmt),
                f"Create or replace function {self.schema}.{self.name}({self.identity_args})",
                lock=LockMode.NONE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateOrReplaceFunction | DropFunction]:
        prev = _find_function(before, self.schema, self.name, self.identity_args)
        if prev is None:
            return (
                DropFunction(
                    schema=self.schema,
                    name=self.name,
                    identity_args=self.identity_args,
                    if_exists=True,
                    cascade=False,
                ),
            )
        prev = _require_prev_def(
            prev, self.op_kind, f"function {self.schema}.{self.name}({self.identity_args})"
        )
        return (
            CreateOrReplaceFunction(
                schema=prev.schema,
                name=prev.name,
                identity_args=prev.identity_args,
                definition=prev.definition,
                body_sha256=prev.body_sha256,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropFunction(_SchemaObjOp):
    op_kind: ClassVar[str] = "drop_function"
    schema: str
    name: str
    identity_args: str = ""
    if_exists: bool = True
    cascade: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropFunction:
        return cls(
            schema=req_str(data, "schema"),
            name=req_str(data, "name"),
            identity_args=req_str_default(data, "identity_args", default=""),
            if_exists=req_bool(data, "if_exists", default=True),
            cascade=req_bool(data, "cascade", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        sig = _fn_sig(self.schema, self.name, self.identity_args)
        return replace(
            snapshot,
            functions=tuple(
                fn
                for fn in snapshot.functions
                if _fn_sig(fn.schema, fn.name, fn.identity_args) != sig
            ),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        sig = f"{self.schema}.{self.name}({self.identity_args})"
        return _drop_hazard(
            "drop_function",
            f"Dropping function {sig!r} permanently removes it.",
            "Pass allow_destructive=True if removing this routine is intentional.",
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset(
            {
                dep_absent(
                    "function", self.schema, "", f"{self.name}({_norm_args(self.identity_args)})"
                )
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        arg_types = [p.strip() for p in self.identity_args.split(",") if p.strip()]
        ddl = RustCompiledDdl.drop_function(
            self.schema, self.name, arg_types, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            self._step(
                ddl,
                f"Drop function {self.schema}.{self.name}({self.identity_args})",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.DESTRUCTIVE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateOrReplaceFunction]:
        if self.cascade:
            raise IrreversibleMigrationError(
                f"Cannot reverse 'drop_function' CASCADE on "
                f"{self.schema}.{self.name}({self.identity_args})."
            )
        prev = _require_prev_def(
            _find_function(before, self.schema, self.name, self.identity_args),
            self.op_kind,
            f"function {self.schema}.{self.name}({self.identity_args})",
        )
        return (
            CreateOrReplaceFunction(
                schema=prev.schema,
                name=prev.name,
                identity_args=prev.identity_args,
                definition=prev.definition,
                body_sha256=prev.body_sha256,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateOrReplaceTrigger(_CreateObjOp):
    op_kind: ClassVar[str] = "create_or_replace_trigger"
    schema: str
    table: str
    name: str
    definition: str
    body_sha256: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreateOrReplaceTrigger:
        return cls(
            schema=req_str(data, "schema"),
            table=req_str(data, "table"),
            name=req_str(data, "name"),
            definition=req_str(data, "definition"),
            body_sha256=req_str_default(data, "body_sha256", default=""),
        )

    @property
    def target_table(self) -> str | None:
        return self.table

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        trg = TriggerSnapshot(
            schema=self.schema,
            table=self.table,
            name=self.name,
            definition=self.definition,
            body_sha256=self.body_sha256,
        )
        return replace(snapshot, triggers=_upsert(snapshot.triggers, trg))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep("trigger", self.schema, self.table, self.name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return frozenset({dep("table", self.schema, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        stmt, _ = _validate_ddl(self.definition, _CREATE_TRIGGER_RE, "CreateOrReplaceTrigger")
        return (
            self._step(
                RustCompiledDdl.legacy_routine(_as_create_or_replace_trigger(stmt)),
                f"Create or replace trigger {self.schema}.{self.table}.{self.name}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateOrReplaceTrigger | DropTrigger, ...]:
        key = (self.schema, self.table, self.name)
        prev = next((tr for tr in before.triggers if tr.key == key), None)
        if prev is None:
            return (
                DropTrigger(
                    schema=self.schema,
                    table=self.table,
                    name=self.name,
                    if_exists=True,
                    cascade=False,
                ),
            )
        prev = _require_prev_def(
            prev, self.op_kind, f"trigger {self.schema}.{self.table}.{self.name}"
        )
        recreate = CreateOrReplaceTrigger(
            schema=prev.schema,
            table=prev.table,
            name=prev.name,
            definition=prev.definition,
            body_sha256=prev.body_sha256,
        )
        if _CONSTRAINT_TRIGGER_RE.match(_LEAD_COMMENT_RE.sub("", prev.definition)):
            return (
                DropTrigger(
                    schema=prev.schema,
                    table=prev.table,
                    name=prev.name,
                    if_exists=True,
                    cascade=False,
                ),
                recreate,
            )
        return (recreate,)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropTrigger(_SchemaObjOp):
    op_kind: ClassVar[str] = "drop_trigger"
    schema: str
    table: str
    name: str
    if_exists: bool = True
    cascade: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropTrigger:
        return cls(
            schema=req_str(data, "schema"),
            table=req_str(data, "table"),
            name=req_str(data, "name"),
            if_exists=req_bool(data, "if_exists", default=True),
            cascade=req_bool(data, "cascade", default=False),
        )

    @property
    def target_table(self) -> str | None:
        return self.table

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        key = (self.schema, self.table, self.name)
        return replace(snapshot, triggers=tuple(tr for tr in snapshot.triggers if tr.key != key))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return _drop_hazard(
            "drop_trigger",
            f"Dropping trigger {self.name!r} on {self.schema}.{self.table}.",
            "Pass allow_destructive=True if dropping this trigger is intentional.",
            table=self.table,
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep_absent("trigger", self.schema, self.table, self.name)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        ddl = RustCompiledDdl.drop_trigger(
            self.schema, self.table, self.name, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            self._step(
                ddl,
                f"Drop trigger {self.schema}.{self.table}.{self.name}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.DESTRUCTIVE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateOrReplaceTrigger]:
        if self.cascade:
            raise IrreversibleMigrationError(
                f"Cannot reverse 'drop_trigger' CASCADE on {self.schema}.{self.table}.{self.name}."
            )
        key = (self.schema, self.table, self.name)
        prev = _require_prev_def(
            next((tr for tr in before.triggers if tr.key == key), None),
            self.op_kind,
            f"trigger {self.schema}.{self.table}.{self.name}",
        )
        return (
            CreateOrReplaceTrigger(
                schema=prev.schema,
                table=prev.table,
                name=prev.name,
                definition=prev.definition,
                body_sha256=prev.body_sha256,
            ),
        )
