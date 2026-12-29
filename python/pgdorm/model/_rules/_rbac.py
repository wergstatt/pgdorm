"""Declarative PostgreSQL RBAC (`Role`, `Grant`) and RLS (`Policy`, `policy_of`) primitives."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pgdorm.enums import PolicyCmd, Privilege
from pgdorm.model._expr import (
    BoolPredicate,
    ExprNode,
    PolicySubqueryCheck,
    SchemaLintError,
    Setting,
    SettingBase,
    coerce_bool_predicate,
    policy_subqueries,
    to_policy_sql,
    try_table_meta,
    validate_schema_name,
    validate_snake_ident,
)
from pgdorm.model._fields import ColBase

_VALID_GRANT_KINDS = frozenset({"schema", "table", "tables", "sequences"})
_SCHEMA_PRIVILEGES = frozenset({Privilege.USAGE, Privilege.CREATE, Privilege.ALL})
_SEQUENCE_PRIVILEGES = frozenset(
    {Privilege.USAGE, Privilege.SELECT, Privilege.UPDATE, Privilege.ALL}
)
_TABLE_PRIVILEGES = frozenset(
    {
        Privilege.SELECT,
        Privilege.INSERT,
        Privilege.UPDATE,
        Privilege.DELETE,
        Privilege.TRUNCATE,
        Privilege.REFERENCES,
        Privilege.TRIGGER,
        Privilege.ALL,
    }
)
_COL_TABLE_PRIVILEGES = frozenset(
    {
        Privilege.SELECT,
        Privilege.INSERT,
        Privilege.UPDATE,
        Privilege.REFERENCES,
    }
)
_DEFAULT_TABLE_PRIVS = (
    Privilege.SELECT,
    Privilege.INSERT,
    Privilege.UPDATE,
    Privilege.DELETE,
)


def _validate_privileges(
    privileges: Sequence[Privilege],
    *,
    allowed: frozenset[Privilege],
    kind_label: str,
) -> tuple[Privilege, ...]:
    if isinstance(privileges, (str, bytes)) or not isinstance(privileges, Sequence):
        raise TypeError(
            f"privileges must be a sequence of Privilege enum members (not str), "
            f"got {type(privileges).__name__}"
        )
    if not privileges:
        raise SchemaLintError(f"Grant.{kind_label}() requires at least one Privilege.")
    seen: list[Privilege] = []
    for p in privileges:
        if not isinstance(p, Privilege):
            raise TypeError(f"Grant privileges must be Privilege enum members, got {p!r}")
        if p not in allowed:
            raise SchemaLintError(f"Invalid {kind_label} privilege {p.value!r}.")
        if p not in seen:
            seen.append(p)
    return tuple(seen)


def _validate_grant_schema(schema: object) -> str:
    if not isinstance(schema, str):
        raise TypeError(f"Grant schema must be a str, got {type(schema).__name__}")
    return validate_schema_name(schema)


@runtime_checkable
class _HasColumns(Protocol):
    columns: Mapping[str, object]


def _validate_grant_columns(
    table: type[object],
    table_cols: Mapping[str, object],
    columns: Sequence[ColBase],
) -> tuple[str, ...]:
    if isinstance(columns, (str, bytes, ColBase)) or not isinstance(columns, Sequence):
        raise TypeError(
            f"Grant.table(..., columns=...) expects a sequence of Col descriptors, "
            f"got {type(columns).__name__}"
        )
    if not columns:
        return ()
    names: list[str] = []
    for c in columns:
        if not isinstance(c, ColBase):
            raise TypeError(
                f"Grant.table(..., columns=...) items must be Col descriptors, got {c!r}"
            )
        if c.is_system:
            raise SchemaLintError(
                f"Grant.table(..., columns=...) cannot target system column '{c.name}'."
            )
        if c.owner is not None and not issubclass(table, c.owner):
            raise SchemaLintError(
                f"Grant.table(..., columns=...): column '{c.name}' does not belong to "
                f"{table.__name__}."
            )
        if c.name not in table_cols:
            raise SchemaLintError(
                f"Grant.table(..., columns=...): unknown column '{c.name}' on {table.__name__}."
            )
        if c.name not in names:
            names.append(c.name)
    return tuple(sorted(names))


@dataclass(frozen=True, kw_only=True, slots=True)
class Grant:
    """Declarative PostgreSQL privilege grant attached to a `Role`."""

    kind: str  # "schema" | "table" | "tables" | "sequences"
    schema_name: str
    table_name: str | None = None
    privileges: tuple[Privilege, ...] = ()
    columns: tuple[str, ...] = ()
    include_schema: bool = True
    include_sequences: bool = True
    default_privileges: bool = True

    def __post_init__(self) -> None:
        if self.kind not in _VALID_GRANT_KINDS:
            raise SchemaLintError(f"Unsupported Grant kind: {self.kind!r}")
        _validate_grant_schema(self.schema_name)
        if self.kind == "table":
            if not self.table_name:
                raise SchemaLintError("Grant(kind='table') requires a non-empty table_name.")
            validate_snake_ident(self.table_name, kind="table name")
            if self.columns:
                clean_cols = tuple(
                    sorted({validate_snake_ident(c, kind="column name") for c in self.columns})
                )
                object.__setattr__(self, "columns", clean_cols)
        elif self.table_name is not None:
            raise SchemaLintError(f"Grant(kind={self.kind!r}) cannot specify `table_name=`.")
        elif self.columns:
            raise SchemaLintError(f"Grant(kind={self.kind!r}) cannot specify `columns=`.")

    @classmethod
    def schema(
        cls,
        schema: str,
        *,
        privileges: Sequence[Privilege] = (Privilege.USAGE,),
        include_sequences: bool = True,
    ) -> Grant:
        s = _validate_grant_schema(schema)
        privs = _validate_privileges(privileges, allowed=_SCHEMA_PRIVILEGES, kind_label="schema")
        return cls(
            kind="schema",
            schema_name=s,
            privileges=privs,
            include_sequences=include_sequences,
        )

    @classmethod
    def table(
        cls,
        table: object,
        *,
        privileges: Sequence[Privilege] = _DEFAULT_TABLE_PRIVS,
        columns: Sequence[ColBase] = (),
    ) -> Grant:
        meta = try_table_meta(table) if isinstance(table, type) else None
        if meta is None or not isinstance(table, type) or table.__name__ in ("Table", "TypeTable"):
            raise SchemaLintError(
                "Grant.table(...) expects a concrete pg.Table or pg.TypeTable subclass, "
                f"got {table!r}"
            )
        if meta.abstract:
            raise SchemaLintError(
                f"Grant.table(...) cannot target abstract table {table.__name__}."
            )
        if meta.temp_mode is not None:
            raise SchemaLintError(
                f"Grant.table(...) cannot target temporary table {table.__name__}."
            )
        if meta.read_only:
            raise SchemaLintError(
                f"Grant.table(...) cannot target read_only=True table {table.__name__}."
            )
        if not meta.schema:
            raise SchemaLintError(f"Grant.table(...) requires a schema on {table.__name__}.")
        table_cols: Mapping[str, object] = meta.columns if isinstance(meta, _HasColumns) else {}
        col_names = _validate_grant_columns(table, table_cols, columns)
        allowed = _COL_TABLE_PRIVILEGES if col_names else _TABLE_PRIVILEGES
        privs = _validate_privileges(privileges, allowed=allowed, kind_label="table")
        return cls(
            kind="table",
            schema_name=meta.schema,
            table_name=meta.table,
            privileges=privs,
            columns=col_names,
        )

    @classmethod
    def tables(
        cls,
        schema: str,
        *,
        privileges: Sequence[Privilege] = _DEFAULT_TABLE_PRIVS,
        include_schema: bool = True,
        include_sequences: bool = True,
        default_privileges: bool = True,
    ) -> Grant:
        s = _validate_grant_schema(schema)
        privs = _validate_privileges(privileges, allowed=_TABLE_PRIVILEGES, kind_label="table")
        return cls(
            kind="tables",
            schema_name=s,
            privileges=privs,
            include_schema=include_schema,
            include_sequences=include_sequences,
            default_privileges=default_privileges,
        )

    @classmethod
    def sequences(
        cls,
        schema: str,
        *,
        privileges: Sequence[Privilege] = (Privilege.USAGE, Privilege.SELECT),
    ) -> Grant:
        s = _validate_grant_schema(schema)
        privs = _validate_privileges(
            privileges, allowed=_SEQUENCE_PRIVILEGES, kind_label="sequences"
        )
        return cls(kind="sequences", schema_name=s, privileges=privs)


def _validate_role_name(name: object, *, allow_public: bool = False) -> str:
    if not isinstance(name, str):
        raise TypeError(f"Role name must be a str, got {type(name).__name__}")
    if allow_public and name.upper() == "PUBLIC":
        return "PUBLIC"
    low = name.lower()
    if low == "public":
        raise SchemaLintError("Role name 'public' is reserved by PostgreSQL.")
    if low.startswith("pg_"):
        raise SchemaLintError(f"Role name {name!r} cannot use the reserved 'pg_' prefix.")
    if low.startswith("_pgdm"):
        raise SchemaLintError(f"Role name {name!r} is reserved for pgdorm internal metadata.")
    return validate_snake_ident(name, kind="role name")


def _validate_grants(grants: Sequence[Grant]) -> tuple[Grant, ...]:
    out: list[Grant] = []
    for g in grants:
        if not isinstance(g, Grant):
            raise TypeError(f"Role grants must be pg.Grant instances, got {type(g).__name__}")
        if g not in out:
            out.append(g)
    return tuple(out)


def _validate_required_settings(
    settings: Sequence[SettingBase],
) -> tuple[SettingBase, ...]:
    if isinstance(settings, Setting):
        raise TypeError(
            "required_settings must be a tuple of pg.Setting instances (missing trailing comma?)."
        )
    out: list[SettingBase] = []
    for s in settings:
        if not isinstance(s, Setting):
            raise TypeError(f"required_settings items must be pg.Setting instances, got {s!r}")
        if s not in out:
            out.append(s)
    return tuple(out)


class Role:
    """Declarative PostgreSQL NOLOGIN role with typed grants and required GUC settings."""

    __slots__ = ("grants", "name", "required_settings")
    name: str
    grants: tuple[Grant, ...]
    required_settings: tuple[SettingBase, ...]

    def __init__(
        self,
        name: str,
        *,
        grants: Sequence[Grant] = (),
        required_settings: Sequence[SettingBase] = (),
    ) -> None:
        self.name = _validate_role_name(name)
        self.grants = _validate_grants(grants)
        self.required_settings = _validate_required_settings(required_settings)

    def grant(self, *grants: Grant) -> Role:
        combined = _validate_grants((*self.grants, *grants))
        return Role(self.name, grants=combined, required_settings=self.required_settings)

    def require_settings(self, *settings: SettingBase) -> Role:
        combined = _validate_required_settings((*self.required_settings, *settings))
        return Role(self.name, grants=self.grants, required_settings=combined)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Role):
            return (self.name, self.grants, self.required_settings) == (
                other.name,
                other.grants,
                other.required_settings,
            )
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.name, self.grants, self.required_settings))

    def __repr__(self) -> str:
        return f"Role({self.name!r}, grants={self.grants!r})"


@dataclass(frozen=True, kw_only=True, slots=True)
class PolicyOf:
    """Deferred RLS policy delegation marker (`pg.policy_of(Parent, cmd=..., via=...)`)."""

    target: type[object]
    cmd: PolicyCmd = PolicyCmd.ALL
    via: ColBase | None = None


def policy_of(
    target: type[object],
    *,
    cmd: PolicyCmd = PolicyCmd.ALL,
    via: ColBase | None = None,
) -> PolicyOf:
    """Delegate a child table's RLS policy to its parent table's effective policies via `EXISTS`."""
    meta = try_table_meta(target) if isinstance(target, type) else None
    is_concrete_table = (
        meta is not None
        and meta.is_table
        and not meta.abstract
        and bool(meta.table)
        and target.__name__ != "Table"
    )
    if not is_concrete_table:
        raise TypeError(f"pg.policy_of(...) requires a concrete pg.Table subclass, got {target!r}")
    if not isinstance(cmd, PolicyCmd):
        raise TypeError(f"pg.policy_of(..., cmd=...) cmd must be a PolicyCmd, got {cmd!r}")
    if via is not None:
        if not isinstance(via, ColBase):
            raise TypeError(f"pg.policy_of(..., via=...) expects a Col descriptor, got {via!r}")
        if via.table_alias is not None:
            raise SchemaLintError("pg.policy_of(..., via=...) does not accept aliased column refs.")
    return PolicyOf(target=target, cmd=cmd, via=via)


def _validate_policy_roles(roles: Sequence[Role | str]) -> tuple[str, ...]:
    if isinstance(roles, (str, bytes, Role)) or not isinstance(roles, Sequence):
        raise TypeError(
            f"Policy roles= must be a sequence of Role or str, got {type(roles).__name__}"
        )
    out: list[str] = []
    for r in roles:
        if isinstance(r, Role):
            rname = r.name
        elif isinstance(r, str):
            rname = _validate_role_name(r, allow_public=True)
        else:
            raise TypeError(f"Policy roles= entries must be Role or str, got {type(r).__name__}")
        if rname not in out:
            out.append(rname)
    return tuple(out)


def _compile_policy_clause(
    clause: BoolPredicate | PolicyOf | None, *, label: str
) -> tuple[str | None, ExprNode | None, PolicyOf | None, tuple[PolicySubqueryCheck, ...]]:
    if clause is None:
        return None, None, None, ()
    if isinstance(clause, PolicyOf):
        return None, None, clause, ()
    pred = coerce_bool_predicate(clause, context=f"pg.Policy(..., {label}=...)")
    node = pred._as_expr_node()
    try:
        sql = to_policy_sql(node)
    except ValueError as exc:
        raise SchemaLintError(f"Invalid pg.Policy {label}= expression: {exc}") from exc
    return sql, node, None, policy_subqueries(node)


class Policy:
    """Declarative PostgreSQL Row-Level Security policy returned by `Table.__policies__()`."""

    __slots__ = (
        "cmd",
        "name",
        "permissive",
        "roles",
        "subquery_checks",
        "using_delegate",
        "using_expr",
        "using_sql",
        "with_check_delegate",
        "with_check_expr",
        "with_check_sql",
    )
    name: str
    cmd: PolicyCmd
    permissive: bool
    roles: tuple[str, ...]
    using_sql: str | None
    with_check_sql: str | None
    using_expr: ExprNode | None
    with_check_expr: ExprNode | None
    using_delegate: PolicyOf | None
    with_check_delegate: PolicyOf | None
    subquery_checks: tuple[PolicySubqueryCheck, ...]

    def __init__(
        self,
        name: str,
        *,
        cmd: PolicyCmd = PolicyCmd.ALL,
        permissive: bool = True,
        roles: Sequence[Role | str] = (),
        using: BoolPredicate | PolicyOf | None = None,
        with_check: BoolPredicate | PolicyOf | None = None,
    ) -> None:
        if not isinstance(name, str):
            raise TypeError(f"Policy name must be a str, got {type(name).__name__}")
        self.name = validate_snake_ident(name, kind="policy name")
        if not isinstance(cmd, PolicyCmd):
            raise TypeError(f"Policy cmd= must be a PolicyCmd enum member, got {cmd!r}")
        if not isinstance(permissive, bool):
            raise TypeError(f"Policy permissive= must be a bool, got {permissive!r}")
        if cmd is PolicyCmd.INSERT and using is not None:
            raise SchemaLintError("PolicyCmd.INSERT forbids `using`; pass `with_check=` instead.")
        if cmd is PolicyCmd.SELECT and with_check is not None:
            raise SchemaLintError("PolicyCmd.SELECT forbids `with_check`; pass `using=` instead.")
        if cmd is PolicyCmd.DELETE and with_check is not None:
            raise SchemaLintError("PolicyCmd.DELETE forbids `with_check`; pass `using=` instead.")
        if using is None and with_check is None:
            raise SchemaLintError(
                "pg.Policy(...) requires at least one of `using=` or `with_check=`."
            )
        self.cmd = cmd
        self.permissive = permissive
        self.roles = _validate_policy_roles(roles)
        u_sql, u_expr, u_del, u_checks = _compile_policy_clause(using, label="using")
        wc_sql, wc_expr, wc_del, wc_checks = _compile_policy_clause(with_check, label="with_check")
        self.using_sql = u_sql
        self.using_expr = u_expr
        self.using_delegate = u_del
        self.with_check_sql = wc_sql
        self.with_check_expr = wc_expr
        self.with_check_delegate = wc_del
        self.subquery_checks = (*u_checks, *wc_checks)

    def _dedup_key(self) -> tuple[object, ...]:
        u_del = (
            None
            if self.using_delegate is None
            else (
                self.using_delegate.target,
                self.using_delegate.cmd,
                None
                if self.using_delegate.via is None
                else (self.using_delegate.via.owner, self.using_delegate.via.name),
            )
        )
        wc_del = (
            None
            if self.with_check_delegate is None
            else (
                self.with_check_delegate.target,
                self.with_check_delegate.cmd,
                None
                if self.with_check_delegate.via is None
                else (self.with_check_delegate.via.owner, self.with_check_delegate.via.name),
            )
        )
        return (
            Policy,
            self.name,
            self.cmd,
            self.permissive,
            self.roles,
            self.using_sql,
            self.with_check_sql,
            u_del,
            wc_del,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedPolicy:
    """Resolved PostgreSQL RLS policy attached to `Table.__pg_resolved_policies__`."""

    name: str
    cmd: PolicyCmd
    permissive: bool = True
    roles: tuple[str, ...] = ()
    using_sql: str | None = None
    with_check_sql: str | None = None
    using_expr: ExprNode | None = None
    with_check_expr: ExprNode | None = None
    subquery_checks: tuple[PolicySubqueryCheck, ...] = ()
