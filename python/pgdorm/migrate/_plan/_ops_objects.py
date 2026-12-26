"""TypeTable sync, comment, analyze, Python hook, extension, and collation migration ops."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, create_extension_ddl
from pgdorm.enums import _require_enum
from pgdorm.migrate._catalog import (
    CreateCollationDdlSpec,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    PythonAction,
    PythonMigrationFn,
    QueryAction,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    NORM_TO_WIRE_TYPE,
    ColumnRef,
    CompileContext,
    OperationDependency,
    TableRef,
    _BaseOp,
    _TableOp,
    dep,
    hazard,
    parse_seed_pk,
    resolve_column_ref,
    split_table,
)
from pgdorm.migrate.enums import CollationProvider
from pgdorm.model import EXTENSION_SCHEMA, SchemaLintError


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
    table: TableRef
    schema: str | None = None
    pk_column: ColumnRef
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...]
    prune: bool = False

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(self, "pk_column", resolve_column_ref(self.pk_column, self._table_str()))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if not self.prune:
            return ()
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "prune_type_table_rows",
                tname,
                f"Pruning removed rows from TypeTable {tname!r} permanently deletes data.",
                "Pass allow_destructive=True after verifying no rows reference pruned members.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep("type_seeds", eff, bare)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        if not self.seeds:
            return ()
        assert isinstance(self.pk_column, str)
        tname, pk_col = self._table_str(), self.pk_column
        eff, bare = split_table(tname, ctx.schema, self.schema)
        wire_ty = NORM_TO_WIRE_TYPE.get(self.pk_pg_type, self.pk_pg_type)
        typed_seeds = [(parse_seed_pk(k, self.pk_pg_type), v) for k, v in self.seeds]
        seed_q = RustCompiledQuery.compile_type_table_seed(eff, bare, pk_col, wire_ty, typed_seeds)
        steps = [
            MigrationStep(
                action=QueryAction(query=seed_q),
                description=f"Seed new TypeTable rows for {bare}",
                op_kind=self.op_kind,
                target_table=tname,
                lock_mode=LockMode.NONE,
            ),
        ]
        if self.prune:
            prune_q = RustCompiledQuery.compile_type_table_prune(
                eff, bare, pk_col, wire_ty, [pk_val for pk_val, _ in typed_seeds]
            )
            steps.append(
                MigrationStep(
                    action=QueryAction(query=prune_q),
                    description=f"Prune removed TypeTable rows for {bare}",
                    op_kind=self.op_kind,
                    target_table=tname,
                    lock_mode=LockMode.NONE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True)
class AnalyzeTable(_TableOp):
    op_kind: ClassVar[str] = "analyze_table"
    table: TableRef

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.analyze_table(eff, bare)
        return (
            self._step(ddl, f"Analyze {bare}", lock=LockMode.SHARE_UPDATE_EXCLUSIVE, retry=True),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetComment(_TableOp):
    """Set or clear a PostgreSQL `COMMENT ON TABLE` or `COMMENT ON COLUMN`."""

    op_kind: ClassVar[str] = "set_comment"
    table: TableRef
    column: ColumnRef | None = None
    comment: str | None = None
    schema: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.column is not None:
            object.__setattr__(self, "column", resolve_column_ref(self.column, self._table_str()))
        if self.comment is not None:
            if not self.comment:
                raise ValueError(
                    "SetComment forbids empty string comment "
                    "(pass comment=None to clear with IS NULL)."
                )
            if "\0" in self.comment:
                raise ValueError("SetComment comment must not contain NUL bytes.")

    def _col_str(self) -> str | None:
        if self.column is None:
            return None
        assert isinstance(self.column, str)
        return self.column

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        eff, bare = split_table(self._table_str(), schema, self.schema)
        col = self._col_str()
        if col is not None:
            return frozenset({dep("table", eff, bare), dep("col", eff, bare, col)})
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        col = self._col_str()
        action_verb = "Clear" if self.comment is None else "Set"
        if col is None:
            ddl = RustCompiledDdl.comment_on_table(eff, bare, comment=self.comment)
            desc = f"{action_verb} comment on {bare}"
        else:
            ddl = RustCompiledDdl.comment_on_column(eff, bare, col, comment=self.comment)
            desc = f"{action_verb} comment on {bare}.{col}"
        return (
            self._step(
                ddl,
                desc,
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
                hazard=HazardLevel.SAFE,
                transactional=True,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython(_BaseOp):
    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: PythonMigrationFn
    target_table: str | None = None
    atomic: bool = True

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        return (
            MigrationStep(
                action=PythonAction(name=self.name, fn=self.fn, atomic=self.atomic),
                description=f"Run Python migration {self.name}",
                op_kind=self.op_kind,
                target_table=self.target_table,
                transactional=self.atomic,
                separate_tx=self.atomic,
                lock_mode=LockMode.NONE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateExtension(_BaseOp):
    """Install a database-wide extension the schema needs; never dropped by pgdorm."""

    op_kind: ClassVar[str] = "create_extension"
    name: str
    schema: str = EXTENSION_SCHEMA

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep("extensions", "", "")})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        if self.schema != EXTENSION_SCHEMA:
            return frozenset({dep("schema", self.schema, "")})
        return frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = create_extension_ddl(self.name, self.schema)
        return (self._step(ddl, f"Create extension {self.name}", lock=LockMode.NONE),)


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateCollation(_BaseOp):
    """Create a PostgreSQL collation (default `provider=CollationProvider.ICU`)."""

    op_kind: ClassVar[str] = "create_collation"
    name: str
    locale: str
    provider: CollationProvider = CollationProvider.ICU
    deterministic: bool = True
    schema: str | None = None
    if_not_exists: bool = True

    def __post_init__(self) -> None:
        _require_enum(self.provider, CollationProvider, param="provider")

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del current
        return frozenset({dep("collation", self.schema or schema, "", self.name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return frozenset({dep("schema", self.schema, "")}) if self.schema else frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff = self.schema or ctx.schema
        spec = CreateCollationDdlSpec(
            schema=eff,
            name=self.name,
            provider=self.provider,
            locale=self.locale,
            deterministic=self.deterministic,
            if_not_exists=self.if_not_exists,
        )
        ddl = RustCompiledDdl.create_collation(spec)
        return (self._step(ddl, f"Create collation {self.name}", lock=LockMode.NONE),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropCollation(_BaseOp):
    """Drop a PostgreSQL collation (`DROP COLLATION`)."""

    op_kind: ClassVar[str] = "drop_collation"
    name: str
    schema: str | None = None
    if_exists: bool = True
    cascade: bool = False

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "drop_collation",
                None,
                f"Dropping collation {self.name!r} removes it from the schema.",
                "Verify no columns or indexes depend on this collation or pass "
                "allow_destructive=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff = self.schema or ctx.schema
        ddl = RustCompiledDdl.drop_collation(
            eff, self.name, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            self._step(
                ddl,
                f"Drop collation {self.name}",
                hazard=HazardLevel.DESTRUCTIVE,
                retry=True,
            ),
        )


def extension_ops(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    extension_schemas: Mapping[str, str] = frozendict(),
) -> list[CreateExtension]:
    # Create-only: extensions are shared by every schema in the database, so missing ones are
    # added and extra ones (plpgsql, ...) are left alone instead of being reported or dropped.
    return [
        CreateExtension(name=n, schema=extension_schemas.get(n, EXTENSION_SCHEMA))
        for n in desired.extensions
        if n not in current.extensions
    ]
