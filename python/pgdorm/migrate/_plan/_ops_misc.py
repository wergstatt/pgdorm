from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import ClassVar, Literal, NoReturn

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, create_extension_ddl
from pgdorm.enums import _require_enum
from pgdorm.migrate._catalog import (
    HazardLevel,
    IrreversibleMigrationError,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._op_base import (
    NORM_TO_WIRE_TYPE,
    CompileContext,
    OperationDependency,
    _BaseOp,
    _TableOp,
    dep,
    dep_absent,
    hazard,
    ident_len_hazards,
    parse_seed_pk,
    require_table,
    split_table,
    with_table,
)
from pgdorm.migrate._plan._serde import (
    lookup_before_table,
    opt_str,
    req_bool,
    req_enum,
    req_str,
    req_str_default,
    req_str_pairs,
    require_before_column,
    require_before_table,
)
from pgdorm.migrate.enums import GrantScope
from pgdorm.model import EXTENSION_SCHEMA, JsonValue, SchemaLintError
from pgdorm.runtime import Transaction

type _CommentKind = Literal["schema", "table", "column", "view", "materialized_view"]
_COMMENT_KINDS: frozendict[str, _CommentKind] = frozendict(
    {
        "schema": "schema",
        "table": "table",
        "column": "column",
        "view": "view",
        "materialized_view": "materialized_view",
    }
)


def check_type_table_immutability(
    table: str,
    old_seeds: tuple[tuple[str, str], ...],
    new_seeds: tuple[tuple[str, str], ...],
) -> None:
    old_map = dict(old_seeds)
    for pk_val, new_code in new_seeds:
        if (old_code := old_map.get(pk_val)) is not None and old_code != new_code:
            raise SchemaLintError(
                f"TypeTable {table!r}: cannot update code for existing id={pk_val} "
                f"({old_code!r} -> {new_code!r}); TypeTable (id, code) pairs are immutable — "
                "add a new member and remove the unused old one instead."
            )


def build_sync_type_table_diff(
    tname: str,
    cur_seeds: tuple[tuple[str, str], ...],
    des_seeds: tuple[tuple[str, str], ...],
    pk_info: tuple[str, str] | None,
) -> list[SyncTypeTable]:
    if not des_seeds or des_seeds == cur_seeds:
        return []
    check_type_table_immutability(tname, cur_seeds, des_seeds)
    if pk_info is None:  # pragma: no cover - TypeTable always has a PK
        return []
    removed = bool({k for k, _ in cur_seeds} - {k for k, _ in des_seeds})
    return [
        SyncTypeTable(
            table=tname, pk_column=pk_info[0], pk_pg_type=pk_info[1], seeds=des_seeds, prune=removed
        )
    ]


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncTypeTable(_TableOp):
    op_kind: ClassVar[str] = "sync_type_table"
    table: str
    schema: str | None = None
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...]
    prune: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SyncTypeTable:
        return cls(
            table=req_str(data, "table"),
            schema=opt_str(data, "schema"),
            pk_column=req_str(data, "pk_column"),
            pk_pg_type=req_str(data, "pk_pg_type"),
            seeds=req_str_pairs(data, "seeds"),
            prune=req_bool(data, "prune", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind, schema=self.schema)
        check_type_table_immutability(self.table, tbl.type_seeds, self.seeds)
        return with_table(snapshot, replace(tbl, type_seeds=tuple(sorted(self.seeds))))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if not self.prune:
            return ()
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "prune_type_table_rows",
                self.table,
                f"Pruning removed rows from TypeTable {self.table!r} permanently deletes data.",
                "Pass allow_destructive=True after verifying no rows reference pruned members.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        return frozenset({dep("type_seeds", eff, bare)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        if not self.seeds:
            return ()
        eff, bare = split_table(self.table, ctx.schema, self.schema)
        wire_ty = NORM_TO_WIRE_TYPE.get(self.pk_pg_type, self.pk_pg_type)
        typed_seeds = [(parse_seed_pk(k, self.pk_pg_type), v) for k, v in self.seeds]
        seed_q = RustCompiledQuery.compile_type_table_seed(
            eff, bare, self.pk_column, wire_ty, typed_seeds
        )
        steps = [
            MigrationStep(
                action=QueryAction(query=seed_q),
                description=f"Seed new TypeTable rows for {bare}",
                op_kind=self.op_kind,
                target_table=self.table,
                lock_mode=LockMode.NONE,
            ),
        ]
        if self.prune:
            prune_q = RustCompiledQuery.compile_type_table_prune(
                eff, bare, self.pk_column, wire_ty, [pk_val for pk_val, _ in typed_seeds]
            )
            steps.append(
                MigrationStep(
                    action=QueryAction(query=prune_q),
                    description=f"Prune removed TypeTable rows for {bare}",
                    op_kind=self.op_kind,
                    target_table=self.table,
                    lock_mode=LockMode.NONE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                )
            )
        return tuple(steps)

    def reverse(self, before: SchemaSnapshot) -> tuple[SyncTypeTable, ...]:
        tbl = require_before_table(before, self.table, self.op_kind, schema=self.schema)
        if tbl.type_seeds == self.seeds or not tbl.type_seeds:
            return ()
        return (replace(self, seeds=tbl.type_seeds, prune=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class BackfillEnumFkSpec:
    schema: str
    table: str
    fk_col: str
    old_col: str
    type_schema: str
    type_table: str
    type_pk: str


@dataclass(frozen=True, kw_only=True, slots=True)
class BackfillEnumFk(_TableOp):
    """Backfill a new TypeTable FK column from a legacy PG enum column before dropping it."""

    op_kind: ClassVar[str] = "backfill_enum_fk"
    table: str
    fk_col: str
    old_col: str
    type_table: str
    type_pk: str
    schema: str | None = None
    type_schema: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> BackfillEnumFk:
        return cls(
            table=req_str(data, "table"),
            fk_col=req_str(data, "fk_col"),
            old_col=req_str(data, "old_col"),
            type_table=req_str(data, "type_table"),
            type_pk=req_str(data, "type_pk"),
            schema=opt_str(data, "schema"),
            type_schema=opt_str(data, "type_schema"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        require_table(snapshot, self.table, self.op_kind, schema=self.schema)
        return snapshot

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        return frozenset(
            {
                dep("backfill", eff, bare, self.fk_col),
                dep_absent("col_dep", eff, bare, self.old_col),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        t_eff = self.type_schema or eff
        return frozenset(
            {
                dep("table", eff, bare),
                dep("col", eff, bare, self.fk_col),
                dep("table", t_eff, self.type_table),
                dep("type_seeds", t_eff, self.type_table),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema, self.schema)
        ddl = RustCompiledDdl.backfill_enum_fk(
            BackfillEnumFkSpec(
                schema=eff,
                table=bare,
                fk_col=self.fk_col,
                old_col=self.old_col,
                type_schema=self.type_schema or eff,
                type_table=self.type_table,
                type_pk=self.type_pk,
            )
        )
        return (
            self._step(
                ddl,
                f"Backfill {bare}.{self.fk_col} from {self.old_col} via {self.type_table}",
                lock=LockMode.NONE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> NoReturn:
        del before
        raise IrreversibleMigrationError(
            f"Operation 'backfill_enum_fk' on {self.table}.{self.fk_col} mutates row values "
            "and cannot be rolled back automatically."
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AnalyzeTable(_TableOp):
    op_kind: ClassVar[str] = "analyze_table"
    table: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AnalyzeTable:
        return cls(table=req_str(data, "table"))

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.analyze_table(eff, bare)
        return (
            self._step(ddl, f"Analyze {bare}", lock=LockMode.SHARE_UPDATE_EXCLUSIVE, retry=True),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[()]:
        del before
        return ()


@dataclass(frozen=True, kw_only=True, slots=True)
class RepackTableDdlSpec:
    schema: str
    table: str
    using_index: str | None = None
    concurrently: bool = True
    analyze: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class RepackTable(_TableOp):
    """PostgreSQL 19+ `REPACK` table compaction (`CONCURRENTLY` by default)."""

    op_kind: ClassVar[str] = "repack_table"
    table: str
    concurrently: bool = True
    using_index: str | None = None
    analyze: bool = True
    schema: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> RepackTable:
        return cls(
            table=req_str(data, "table"),
            concurrently=req_bool(data, "concurrently", default=True),
            using_index=opt_str(data, "using_index"),
            analyze=req_bool(data, "analyze", default=True),
            schema=opt_str(data, "schema"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        require_table(snapshot, self.table, self.op_kind, schema=self.schema)
        return snapshot

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if self.concurrently:
            return (
                hazard(
                    HazardLevel.LOCK_SENSITIVE,
                    "repack_table_concurrently",
                    self.table,
                    f"REPACK (CONCURRENTLY) on {self.table!r} requires PostgreSQL 19+, "
                    "logical decoding, a free replication slot, and a brief exclusive swap.",
                    "Verify `pgdorm doctor` reports REPACK (CONCURRENTLY) ready "
                    "in `server_version` before running.",
                ),
            )
        return (
            hazard(
                HazardLevel.LOCK_SENSITIVE,
                "repack_table_exclusive",
                self.table,
                f"Non-concurrent REPACK on {self.table!r} holds ACCESS EXCLUSIVE "
                "for the full table rewrite, blocking all reads and writes.",
                "Use concurrently=True (the default) for online compaction.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema, self.schema)
        ddl = RustCompiledDdl.repack_table(
            RepackTableDdlSpec(
                schema=eff,
                table=bare,
                using_index=self.using_index,
                concurrently=self.concurrently,
                analyze=self.analyze,
            )
        )
        mode = " (CONCURRENTLY)" if self.concurrently else ""
        # PG 19 forbids both REPACK (CONCURRENTLY) and REPACK (ANALYZE) inside a TX block.
        return (
            self._step(
                ddl,
                f"Repack{mode} {bare}",
                lock=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE
                    if self.concurrently
                    else LockMode.ACCESS_EXCLUSIVE
                ),
                hazard=HazardLevel.LOCK_SENSITIVE,
                transactional=not (self.concurrently or self.analyze),
                retry=True,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[()]:
        del before
        return ()


@dataclass(frozen=True, kw_only=True, slots=True)
class EnableRls(_TableOp):
    op_kind: ClassVar[str] = "enable_rls"
    table: str
    force: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> EnableRls:
        return cls(table=req_str(data, "table"), force=req_bool(data, "force", default=True))

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        if (tbl := lookup_before_table(snapshot, self.table)) is None:
            return snapshot
        return with_table(
            snapshot, replace(tbl, rls_enabled=True, rls_forced=tbl.rls_forced or self.force)
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        steps = [
            self._step(
                RustCompiledDdl.enable_rls(eff, bare, force=False),
                f"Enable RLS on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            )
        ]
        if self.force:
            steps.append(
                self._step(
                    RustCompiledDdl.enable_rls(eff, bare, force=True),
                    f"Force RLS on {bare}",
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                )
            )
        return tuple(steps)

    def reverse(self, before: SchemaSnapshot) -> tuple[DisableRls, ...]:
        tbl = lookup_before_table(before, self.table)
        need_disable = True if tbl is None else not tbl.rls_enabled
        need_no_force = self.force and (True if tbl is None else not tbl.rls_forced)
        if not need_disable and not need_no_force:
            return ()
        return (DisableRls(table=self.table, disable=need_disable, no_force=need_no_force),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DisableRls(_TableOp):
    op_kind: ClassVar[str] = "disable_rls"
    table: str
    disable: bool = True
    no_force: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DisableRls:
        return cls(
            table=req_str(data, "table"),
            disable=req_bool(data, "disable", default=True),
            no_force=req_bool(data, "no_force", default=True),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        if (tbl := lookup_before_table(snapshot, self.table)) is None:
            return snapshot
        return with_table(
            snapshot,
            replace(
                tbl,
                rls_enabled=False if self.disable else tbl.rls_enabled,
                rls_forced=False if self.no_force else tbl.rls_forced,
            ),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            hazard(
                HazardLevel.BREAKING,
                "disable_rls",
                self.table,
                f"Disabling row-level security on {self.table!r} exposes previously filtered rows.",
                "Verify tenant isolation or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        steps: list[MigrationStep] = []
        if self.no_force:
            steps.append(
                self._step(
                    RustCompiledDdl.disable_rls(eff, bare, no_force=True),
                    f"Remove FORCE RLS on {bare}",
                    hazard=HazardLevel.BREAKING,
                    retry=True,
                )
            )
        if self.disable:
            steps.append(
                self._step(
                    RustCompiledDdl.disable_rls(eff, bare, no_force=False),
                    f"Disable RLS on {bare}",
                    hazard=HazardLevel.BREAKING,
                    retry=True,
                )
            )
        return tuple(steps)

    def reverse(self, before: SchemaSnapshot) -> tuple[EnableRls, ...]:
        tbl = lookup_before_table(before, self.table)
        if tbl is not None and tbl.rls_enabled:
            return (EnableRls(table=self.table, force=tbl.rls_forced and self.no_force),)
        return ()


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicy(_TableOp):
    op_kind: ClassVar[str] = "create_policy"
    table: str
    name: str
    using_sql: str
    with_check_sql: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreatePolicy:
        return cls(
            table=req_str(data, "table"),
            name=req_str(data, "name"),
            using_sql=req_str(data, "using_sql"),
            with_check_sql=opt_str(data, "with_check_sql"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        if (tbl := lookup_before_table(snapshot, self.table)) is None:
            return snapshot
        policies = tuple(sorted({*tbl.policies, self.name}))
        return with_table(snapshot, replace(tbl, policies=policies))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.name, self.table)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        validate_sql_fragment(self.using_sql, label=f"policy USING on {self.name!r}")
        validate_sql_fragment(self.with_check_sql, label=f"policy WITH CHECK on {self.name!r}")
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.create_policy(
            eff, bare, self.name, self.using_sql, with_check_sql=self.with_check_sql
        )
        return (
            self._step(
                ddl,
                f"Create RLS policy {self.name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[DropPolicy]:
        del before
        return (DropPolicy(table=self.table, name=self.name, if_exists=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropPolicy(_TableOp):
    op_kind: ClassVar[str] = "drop_policy"
    table: str
    name: str
    if_exists: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropPolicy:
        return cls(
            table=req_str(data, "table"),
            name=req_str(data, "name"),
            if_exists=req_bool(data, "if_exists", default=True),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        if (tbl := lookup_before_table(snapshot, self.table)) is None:
            return snapshot
        return with_table(
            snapshot, replace(tbl, policies=tuple(p for p in tbl.policies if p != self.name))
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            hazard(
                HazardLevel.BREAKING,
                "drop_policy",
                self.table,
                f"Dropping RLS policy {self.name!r} on {self.table!r} changes row visibility.",
                "Verify tenant isolation or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.drop_policy(eff, bare, self.name, if_exists=self.if_exists)
        return (
            self._step(
                ddl,
                f"Drop RLS policy {self.name} on {bare}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> NoReturn:
        del before
        raise IrreversibleMigrationError(
            f"Operation 'drop_policy' ({self.name!r} on {self.table!r}) is irreversible "
            "because policy USING/WITH CHECK expressions are not stored in SchemaSnapshot."
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSchema(_BaseOp):
    op_kind: ClassVar[str] = "grant_schema"
    schema: str
    role: str
    scope: GrantScope = GrantScope.SCHEMA_USAGE

    def __post_init__(self) -> None:
        _require_enum(self.scope, GrantScope, param="scope")

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> GrantSchema:
        return cls(
            schema=req_str(data, "schema"),
            role=req_str(data, "role"),
            scope=req_enum(data, "scope", GrantScope, default=GrantScope.SCHEMA_USAGE),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.grant_schema(self.schema, self.role, self.scope)
        return (
            self._step(
                ddl, f"Grant {self.scope} on {self.schema} to {self.role}", lock=LockMode.NONE
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[RevokeSchema]:
        del before
        return (RevokeSchema(schema=self.schema, role=self.role, scope=self.scope),)


@dataclass(frozen=True, kw_only=True, slots=True)
class RevokeSchema(_BaseOp):
    op_kind: ClassVar[str] = "revoke_schema"
    schema: str
    role: str
    scope: GrantScope = GrantScope.SCHEMA_USAGE

    def __post_init__(self) -> None:
        _require_enum(self.scope, GrantScope, param="scope")

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> RevokeSchema:
        return cls(
            schema=req_str(data, "schema"),
            role=req_str(data, "role"),
            scope=req_enum(data, "scope", GrantScope, default=GrantScope.SCHEMA_USAGE),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            hazard(
                HazardLevel.BREAKING,
                "revoke_schema",
                None,
                f"Revoking {self.scope} on {self.schema!r} from {self.role!r} blocks access.",
                "Verify active roles or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        ddl = RustCompiledDdl.revoke_schema(self.schema, self.role, self.scope)
        return (
            self._step(
                ddl,
                f"Revoke {self.scope} on {self.schema} from {self.role}",
                lock=LockMode.NONE,
                hazard=HazardLevel.BREAKING,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[GrantSchema]:
        del before
        return (GrantSchema(schema=self.schema, role=self.role, scope=self.scope),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropSequence(_BaseOp):
    op_kind: ClassVar[str] = "drop_sequence"
    name: str
    seq_schema: str | None = None
    table: str | None = None
    column: str | None = None
    if_exists: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropSequence:
        return cls(
            name=req_str(data, "name"),
            seq_schema=opt_str(data, "seq_schema"),
            table=opt_str(data, "table"),
            column=opt_str(data, "column"),
            if_exists=req_bool(data, "if_exists", default=True),
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:  # pragma: no cover - exercised by live PG serial tests
        if self.table is not None and self.column is not None:
            eff, bare = split_table(self.table, schema)
            return frozenset({dep_absent("default", eff, bare, self.column)})
        return frozenset()

    def compile_steps(
        self, ctx: CompileContext
    ) -> tuple[MigrationStep, ...]:  # pragma: no cover - exercised by live PG serial tests
        target_schema = self.seq_schema or ctx.schema
        ddl = RustCompiledDdl.drop_sequence(target_schema, self.name, self.if_exists)
        return (self._step(ddl, f"Drop sequence {target_schema}.{self.name}", retry=True),)

    def reverse(self, before: SchemaSnapshot) -> NoReturn:
        del before
        raise IrreversibleMigrationError(
            f"Operation 'drop_sequence' ({self.name!r}) is irreversible because sequence "
            "definitions and runtime values are not captured in SchemaSnapshot."
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetTablePersistence(_TableOp):
    op_kind: ClassVar[str] = "set_table_persistence"
    table: str
    unlogged: bool

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SetTablePersistence:
        return cls(
            table=req_str(data, "table"),
            unlogged=req_bool(data, "unlogged", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        return with_table(snapshot, replace(tbl, unlogged=self.unlogged))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if is_new_table:
            return ()
        mode = "UNLOGGED" if self.unlogged else "LOGGED"
        level = HazardLevel.DESTRUCTIVE if self.unlogged else HazardLevel.LOCK_SENSITIVE
        msg = (
            f"Downgrading {self.table!r} to UNLOGGED disables crash durability and WAL replication "
            "(table truncates on crash/failover) and rewrites under ACCESS EXCLUSIVE."
            if self.unlogged
            else f"Changing table persistence to {mode} rewrites the table under ACCESS EXCLUSIVE."
        )
        return (
            hazard(
                level,
                "table_persistence_rewrite",
                self.table,
                msg,
                "Pass allow_destructive=True if crash-unsafe UNLOGGED storage is intended."
                if self.unlogged
                else None,
            ),
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.set_table_persistence(eff, bare, self.unlogged)
        mode = "UNLOGGED" if self.unlogged else "LOGGED"
        level = HazardLevel.DESTRUCTIVE if self.unlogged else HazardLevel.LOCK_SENSITIVE
        return (self._step(ddl, f"Set table {bare} to {mode}", hazard=level),)

    def reverse(self, before: SchemaSnapshot) -> tuple[SetTablePersistence, ...]:
        tbl = lookup_before_table(before, self.table)
        prev = tbl.unlogged if tbl is not None else (not self.unlogged)
        if prev == self.unlogged:
            return ()
        return (SetTablePersistence(table=self.table, unlogged=prev),)


@dataclass(frozen=True, kw_only=True, slots=True)
class SetComment(_BaseOp):
    op_kind: ClassVar[str] = "set_comment"
    kind: _CommentKind
    table: str | None = None
    column: str | None = None
    comment: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SetComment:
        raw_kind = req_str(data, "kind")
        kind = _COMMENT_KINDS.get(raw_kind)
        if kind is None:
            raise MigrationError(f"Invalid comment target kind: {raw_kind!r}")
        return cls(
            kind=kind,
            table=opt_str(data, "table"),
            column=opt_str(data, "column"),
            comment=opt_str(data, "comment"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        if self.kind == "schema" or self.table is None:
            return replace(snapshot, schema_comment=self.comment)
        tbl = require_table(snapshot, self.table, self.op_kind)
        if self.kind == "table":
            return with_table(snapshot, replace(tbl, comment=self.comment))
        new_cols = tuple(
            replace(c, comment=self.comment) if c.name == self.column else c for c in tbl.columns
        )
        return with_table(snapshot, replace(tbl, columns=new_cols))

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        if self.table and self.kind == "table":
            eff, bare = split_table(self.table, schema)
            return frozenset({dep("table", eff, bare)})
        if self.table and self.kind == "column" and self.column:
            eff, bare = split_table(self.table, schema)
            return frozenset({dep("table", eff, bare), dep("col", eff, bare, self.column)})
        return frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff_schema, eff_table = (
            split_table(self.table, ctx.schema) if self.table else (ctx.schema, None)
        )
        ddl = RustCompiledDdl.set_comment(
            self.kind, eff_schema, eff_table, self.column, self.comment
        )
        target = (
            f"{self.table or ctx.schema}.{self.column}"
            if self.column
            else (self.table or ctx.schema)
        )
        action = "Set" if self.comment is not None else "Clear"
        return (self._step(ddl, f"{action} comment on {self.kind} {target}"),)

    def reverse(self, before: SchemaSnapshot) -> tuple[SetComment, ...]:
        if self.kind in ("view", "materialized_view"):
            raise IrreversibleMigrationError(
                f"Cannot reverse 'set_comment' on {self.kind}: prior comment is not stored."
            )
        if self.kind == "schema" or self.table is None:
            prev = before.schema_comment
        elif self.kind == "table":
            prev = require_before_table(before, self.table, self.op_kind).comment
        else:
            if self.column is None:
                raise IrreversibleMigrationError(
                    "Cannot reverse column 'set_comment': column name is missing."
                )
            _, col = require_before_column(before, self.table, self.column, self.op_kind)
            prev = col.comment
        if prev == self.comment:
            return ()
        return (SetComment(kind=self.kind, table=self.table, column=self.column, comment=prev),)


@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython(_BaseOp):
    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: Callable[[Transaction], Awaitable[None]]
    target_table: str | None = None
    reverse_fn: Callable[[Transaction], Awaitable[None]] | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> NoReturn:
        del data
        raise MigrationError(
            "Cannot deserialize 'run_python' op from structural JSON; author Python migrations "
            "with `pgdorm migration new` or pass local `migrations=` to `rollback_schema()`."
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        return (
            MigrationStep(
                action=PythonAction(name=self.name, fn=self.fn),
                description=f"Run Python migration {self.name}",
                op_kind=self.op_kind,
                target_table=self.target_table,
                separate_tx=True,
                lock_mode=LockMode.NONE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[RunPython]:
        del before
        if self.reverse_fn is None:
            raise IrreversibleMigrationError(
                f"RunPython {self.name!r} has no reverse_fn and cannot be rolled back."
            )
        return (replace(self, name=f"reverse_{self.name}", fn=self.reverse_fn, reverse_fn=self.fn),)


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateExtension(_BaseOp):
    """Install a database-wide extension the schema needs; never dropped by pgdorm."""

    op_kind: ClassVar[str] = "create_extension"
    name: str
    schema: str = EXTENSION_SCHEMA

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreateExtension:
        return cls(
            name=req_str(data, "name"),
            schema=req_str_default(data, "schema", default=EXTENSION_SCHEMA),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return replace(snapshot, extensions=tuple(sorted({*snapshot.extensions, self.name})))

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = create_extension_ddl(self.name, self.schema)
        return (self._step(ddl, f"Create extension {self.name}", lock=LockMode.NONE),)

    def reverse(self, before: SchemaSnapshot) -> tuple[()]:
        del before
        return ()


def extension_ops(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[CreateExtension]:
    # Create-only: extensions are shared by every schema in the database, so missing ones are
    # added and extra ones (plpgsql, ...) are left alone instead of being reported or dropped.
    return [CreateExtension(name=n) for n in desired.extensions if n not in current.extensions]
