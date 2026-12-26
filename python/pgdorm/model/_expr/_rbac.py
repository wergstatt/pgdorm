"""Declarative PostgreSQL capability roles and privilege grants (`pg.Role`, `pg.Grant`)."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from pgdorm._compat import frozendict
from pgdorm._pgdorm import is_pg_keyword, is_valid_pgdorm_ident
from pgdorm.enums import Privilege, _require_enum
from pgdorm.model._expr._types_custom import SchemaLintError, SettingBase, TableRef

type GrantKind = Literal["schema", "table", "tables", "sequences"]

_DEFAULT_SCHEMA_PRIVS: tuple[Privilege, ...] = (Privilege.USAGE,)
_DEFAULT_TABLE_PRIVS: tuple[Privilege, ...] = (
    Privilege.SELECT,
    Privilege.INSERT,
    Privilege.UPDATE,
    Privilege.DELETE,
)
_DEFAULT_SEQUENCE_PRIVS: tuple[Privilege, ...] = (Privilege.USAGE, Privilege.SELECT)

_SCHEMA_PRIVILEGES: frozenset[Privilege] = frozenset({Privilege.USAGE, Privilege.CREATE})
_TABLE_PRIVILEGES: frozenset[Privilege] = frozenset(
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
_SEQUENCE_PRIVILEGES: frozenset[Privilege] = frozenset(
    {Privilege.USAGE, Privilege.SELECT, Privilege.UPDATE, Privilege.ALL}
)

_PRIVILEGES_BY_KIND: frozendict[str, frozenset[Privilege]] = frozendict(
    {
        "schema": _SCHEMA_PRIVILEGES,
        "table": _TABLE_PRIVILEGES,
        "tables": _TABLE_PRIVILEGES,
        "sequences": _SEQUENCE_PRIVILEGES,
    }
)


def validate_identifier(kind: str, owner: str, name: str) -> None:
    """Enforce lowercase snake_case and forbid PostgreSQL 18 R/T/C keywords."""
    if is_pg_keyword(name):
        raise SchemaLintError(
            f"{kind} {owner!r} ({name!r}) cannot use PostgreSQL keyword {name!r}."
        )
    if not is_valid_pgdorm_ident(name):
        raise SchemaLintError(
            f"{kind} {owner!r} ({name!r}) must be lowercase snake_case (`^[a-z][a-z0-9_]*$`)."
        )


def validate_role_name(name: str) -> str:
    """Validate a declarative PostgreSQL role name (forbids PUBLIC, `pg_*`, `_pgdorm*`)."""
    if not isinstance(name, str):
        raise TypeError(f"Role name must be a str, got {type(name).__name__}")
    lower = name.strip().lower()
    if lower == "public":
        raise SchemaLintError("Role name cannot be the reserved PostgreSQL pseudo-role 'public'.")
    if lower.startswith("pg_"):
        raise SchemaLintError(f"Role {name!r} cannot use PostgreSQL-reserved 'pg_' prefix.")
    if lower.startswith("_pgdorm"):
        raise SchemaLintError(f"Role {name!r} cannot use pgdorm-reserved '_pgdorm' prefix.")
    validate_identifier("Role", name, name)
    return name


def _validate_grant_schema(schema: str) -> str:
    if not isinstance(schema, str):
        raise TypeError(f"Grant schema must be a str, got {type(schema).__name__}")
    lower = schema.strip().lower()
    if lower == "_pgdorm":
        raise SchemaLintError("Grant: schema '_pgdorm' is reserved for pgdorm.")
    if lower.startswith("pg_"):
        raise SchemaLintError(f"Grant: schema {schema!r} cannot use PostgreSQL 'pg_' prefix.")
    validate_identifier("Schema", schema, schema)
    return schema


def _coerce_priv_tuple(
    privileges: Sequence[Privilege], *, target_label: str
) -> tuple[Privilege, ...]:
    if isinstance(privileges, (str, bytes)):
        raise TypeError(
            f"Grant.{target_label} privileges must be a sequence of Privilege members, not str."
        )
    return tuple(privileges)


def _normalize_privileges(
    privileges: Sequence[Privilege],
    *,
    allowed: frozenset[Privilege],
    target_label: str,
) -> tuple[Privilege, ...]:
    raw_tuple = _coerce_priv_tuple(privileges, target_label=target_label)
    normalized: list[Privilege] = []
    for raw in raw_tuple:
        priv = _require_enum(raw, Privilege, param="privileges")
        if priv not in allowed:
            expected = ", ".join(sorted(a.value for a in allowed))
            raise SchemaLintError(
                f"Invalid {target_label} privilege {priv.value!r}; expected one of {expected}."
            )
        if priv not in normalized:
            normalized.append(priv)
    if not normalized:
        raise SchemaLintError(f"Grant.{target_label} requires at least one Privilege.")
    return tuple(normalized)


def _validate_grant_table(table: object) -> tuple[str, str]:
    if not (
        isinstance(table, type)
        and hasattr(table, "__pg_table__")
        and hasattr(table, "__pg_abstract__")
        and hasattr(table, "__pg_read_only__")
        and hasattr(table, "__pg_temp_mode__")
    ):
        raise SchemaLintError(
            f"Grant.table(...) expects a concrete pg.Table or pg.TypeTable subclass, got {table!r}"
        )
    if getattr(table, "__pg_abstract__", False):
        raise SchemaLintError(f"Grant.table({table.__name__}) cannot target an abstract table.")
    tbl_name: str = getattr(table, "__pg_table__", "")
    if not tbl_name:
        raise SchemaLintError(
            f"Grant.table(...) expects a concrete pg.Table or pg.TypeTable subclass, got {table!r}"
        )
    if getattr(table, "__pg_temp_mode__", None) is not None:
        raise SchemaLintError(f"Grant.table({table.__name__}) cannot target a temporary table.")
    if getattr(table, "__pg_read_only__", False):
        raise SchemaLintError(
            f"Grant.table({table.__name__}) cannot target a read_only=True table."
        )
    schema: str | None = getattr(table, "__pg_schema__", None)
    return (schema or "public", tbl_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Grant:
    """Declarative PostgreSQL privilege grant attached to a `pg.Role`."""

    kind: GrantKind
    schema_name: str
    table_name: str | None = None
    privileges: tuple[Privilege, ...]
    include_schema: bool = False
    include_sequences: bool = False
    default_privileges: bool = False

    def __post_init__(self) -> None:
        allowed = _PRIVILEGES_BY_KIND.get(self.kind)
        if allowed is None:
            raise SchemaLintError(
                f"Unsupported Grant kind {self.kind!r}; expected schema, table, tables, "
                "or sequences."
            )
        _validate_grant_schema(self.schema_name)
        if self.kind == "table":
            if not isinstance(self.table_name, str) or not self.table_name:
                raise SchemaLintError("Grant(kind='table') requires a non-empty table_name.")
            validate_identifier("Table", self.table_name, self.table_name)
        elif self.table_name is not None:
            raise SchemaLintError(f"Grant(kind={self.kind!r}) cannot specify `table_name=`.")
        privs = _normalize_privileges(
            self.privileges,
            allowed=allowed,
            target_label=self.kind,
        )
        object.__setattr__(self, "privileges", privs)

    @classmethod
    def schema(
        cls,
        schema: str,
        *,
        privileges: Sequence[Privilege] = _DEFAULT_SCHEMA_PRIVS,
        include_sequences: bool = True,
    ) -> Grant:
        """Grant privileges on a schema (and by default USAGE/SELECT on its sequences)."""
        return cls(
            kind="schema",
            schema_name=schema,
            privileges=_coerce_priv_tuple(privileges, target_label="schema"),
            include_sequences=include_sequences,
        )

    @classmethod
    def table(
        cls,
        table: TableRef,
        *,
        privileges: Sequence[Privilege] = _DEFAULT_TABLE_PRIVS,
    ) -> Grant:
        """Grant DML/DDL privileges on a single concrete permanent `pg.Table` / `pg.TypeTable`."""
        schema_name, tbl_name = _validate_grant_table(table)
        return cls(
            kind="table",
            schema_name=schema_name,
            table_name=tbl_name,
            privileges=_coerce_priv_tuple(privileges, target_label="table"),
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
        """Grant privileges on all tables in a schema (plus schema, sequences, and defaults)."""
        return cls(
            kind="tables",
            schema_name=schema,
            privileges=_coerce_priv_tuple(privileges, target_label="tables"),
            include_schema=include_schema,
            include_sequences=include_sequences,
            default_privileges=default_privileges,
        )

    @classmethod
    def sequences(
        cls,
        schema: str,
        *,
        privileges: Sequence[Privilege] = _DEFAULT_SEQUENCE_PRIVS,
    ) -> Grant:
        """Grant privileges on all sequences in a schema."""
        return cls(
            kind="sequences",
            schema_name=schema,
            privileges=_coerce_priv_tuple(privileges, target_label="sequences"),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Role:
    """Declarative PostgreSQL capability/RLS role (`NOLOGIN NOBYPASSRLS`, zero passwords)."""

    name: str = field(kw_only=False)
    grants: tuple[Grant, ...] = ()
    required_settings: tuple[SettingBase, ...] = ()

    def __post_init__(self) -> None:
        validate_role_name(self.name)
        deduped: list[Grant] = []
        for item in self.grants:
            if not isinstance(item, Grant):
                raise TypeError(
                    f"Role {self.name!r} grants must be pg.Grant instances, "
                    f"got {type(item).__name__}"
                )
            if item not in deduped:
                deduped.append(item)
        object.__setattr__(self, "grants", tuple(deduped))
        if isinstance(self.required_settings, SettingBase):
            raise TypeError(
                f"Role {self.name!r} required_settings must be a tuple of pg.Setting instances "
                f"(did you forget a trailing comma: `(setting,)`?)"
            )
        deduped_settings: list[SettingBase] = []
        seen_names: set[str] = set()
        for s_item in self.required_settings:
            if not isinstance(s_item, SettingBase):
                raise TypeError(
                    f"Role {self.name!r} required_settings must be pg.Setting instances, "
                    f"got {type(s_item).__name__}"
                )
            if s_item.name not in seen_names:
                seen_names.add(s_item.name)
                deduped_settings.append(s_item)
        object.__setattr__(self, "required_settings", tuple(deduped_settings))

    def grant(self, *grants: Grant) -> Role:
        """Return a new immutable `Role` with additional `pg.Grant` entries appended."""
        return replace(self, grants=(*self.grants, *grants))

    def require_settings(self, *settings: SettingBase) -> Role:
        """Return a new immutable `Role` requiring these GUC settings on `as_role`/transactions."""
        return replace(self, required_settings=(*self.required_settings, *settings))
