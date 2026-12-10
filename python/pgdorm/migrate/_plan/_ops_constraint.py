from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import _require_enum
from pgdorm.migrate._catalog import (
    CheckSnapshot,
    CreateIndexDdlSpec,
    FkSnapshot,
    HazardLevel,
    IrreversibleMigrationError,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _TableOp,
    dep,
    dep_absent,
    expr_referenced_columns,
    fk_spec,
    hazard,
    ident_len_hazards,
    require_table,
    resolve_table_key,
    split_table,
    uq_cols_key,
    with_table,
)
from pgdorm.migrate._plan._ops_column import DropNotNull, SetNotNull
from pgdorm.migrate._plan._serde import (
    lookup_before_table,
    opt_str,
    req_bool,
    req_enum,
    req_mapping,
    req_str,
    req_str_tuple,
    require_before_table,
)
from pgdorm.migrate.enums import ConstraintKind
from pgdorm.model import JsonValue


@dataclass(frozen=True, kw_only=True, slots=True)
class AddForeignKey(_TableOp):
    op_kind: ClassVar[str] = "add_foreign_key"
    table: str
    fk: FkSnapshot
    schema: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AddForeignKey:
        return cls(
            table=req_str(data, "table"),
            fk=FkSnapshot.from_dict(req_mapping(data, "fk")),
            schema=opt_str(data, "schema"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind, schema=self.schema)
        fks = tuple(
            sorted(
                (*tbl.foreign_keys, replace(self.fk, validated=self.fk.enforced)),
                key=lambda f: f.name,
            )
        )
        return with_table(snapshot, replace(tbl, foreign_keys=fks))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.fk.name, self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        fk, rs = self.fk, self.fk.ref_schema or eff
        return frozenset(
            {
                dep("table", eff, bare),
                dep("table", rs, fk.ref_table),
                dep_absent("constraint", eff, bare, fk.name),
                dep("unique", rs, fk.ref_table, uq_cols_key(fk.ref_columns)),
                dep_absent("pk", rs, fk.ref_table),
                *(dep("col", eff, bare, c) for c in fk.columns),
                *(dep("col", rs, fk.ref_table, rc) for rc in fk.ref_columns),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema, self.schema)
        if ctx.online and not ctx.is_new_table and self.fk.enforced:
            return self._two_phase(
                eff,
                self.fk.name,
                RustCompiledDdl.add_foreign_key(
                    eff, bare, fk_spec(self.fk), not_valid=True, enforced=True
                ),
                f"Add NOT VALID FK {self.fk.name} on {bare}",
                f"Validate FK {self.fk.name} on {bare}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.add_foreign_key(
            eff, bare, fk_spec(self.fk), not_valid=False, enforced=self.fk.enforced
        )
        return (
            self._step(ddl, f"Add FK {self.fk.name} on {bare}", lock=LockMode.SHARE_ROW_EXCLUSIVE),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[DropConstraint]:
        del before
        return (
            DropConstraint(
                table=self.table,
                name=self.fk.name,
                constraint_kind=ConstraintKind.FK,
                schema=self.schema,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddCheck(_TableOp):
    op_kind: ClassVar[str] = "add_check"
    table: str
    check: CheckSnapshot

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AddCheck:
        return cls(
            table=req_str(data, "table"),
            check=CheckSnapshot.from_dict(req_mapping(data, "check")),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        chks = tuple(
            sorted(
                (*tbl.checks, replace(self.check, validated=self.check.enforced)),
                key=lambda c: c.name,
            )
        )
        return with_table(snapshot, replace(tbl, checks=chks))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.check.name, self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        known = known_cols_by_table.get(self.table) or known_cols_by_table.get(bare, set())
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("constraint", eff, bare, self.check.name),
                *(
                    dep("col", eff, bare, c)
                    for c in expr_referenced_columns(self.check.expr_sql, known)
                ),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        validate_sql_fragment(self.check.expr_sql, label=f"CHECK {self.check.name!r}")
        eff, bare = split_table(self.table, ctx.schema)
        if ctx.online and not ctx.is_new_table and self.check.enforced:
            return self._two_phase(
                eff,
                self.check.name,
                RustCompiledDdl.add_check(
                    eff, bare, self.check.name, self.check.expr_sql, not_valid=True, enforced=True
                ),
                f"Add NOT VALID CHECK {self.check.name} on {bare}",
                f"Validate CHECK {self.check.name} on {bare}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.add_check(
            eff,
            bare,
            self.check.name,
            self.check.expr_sql,
            not_valid=False,
            enforced=self.check.enforced,
        )
        return (
            self._step(
                ddl, f"Add CHECK {self.check.name} on {bare}", lock=LockMode.SHARE_ROW_EXCLUSIVE
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[DropConstraint]:
        del before
        return (
            DropConstraint(
                table=self.table, name=self.check.name, constraint_kind=ConstraintKind.CHECK
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddUnique(_TableOp):
    op_kind: ClassVar[str] = "add_unique"
    table: str
    unique: UniqueSnapshot
    transactional_only: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AddUnique:
        return cls(
            table=req_str(data, "table"),
            unique=UniqueSnapshot.from_dict(req_mapping(data, "unique")),
            transactional_only=req_bool(data, "transactional_only", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        uqs = tuple(sorted((*tbl.unique_constraints, self.unique), key=lambda u: u.name))
        return with_table(snapshot, replace(tbl, unique_constraints=uqs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.unique.name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("unique", eff, bare, uq_cols_key(self.unique.columns))})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("constraint", eff, bare, self.unique.name),
                *(dep("col", eff, bare, c) for c in self.unique.columns),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        uq = self.unique
        if ctx.online and not ctx.is_new_table and not self.transactional_only:
            return (
                self._step(
                    RustCompiledDdl.create_index(
                        CreateIndexDdlSpec(
                            schema=eff,
                            table=bare,
                            name=uq.name,
                            columns=list(uq.columns),
                            unique=True,
                            nulls_not_distinct=uq.nulls_not_distinct,
                            concurrently=True,
                        )
                    ),
                    f"Build unique index CONCURRENTLY {uq.name}",
                    op_kind="create_index",
                    transactional=False,
                    lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
                ),
                self._step(
                    RustCompiledDdl.add_unique_using_index(eff, bare, uq.name, uq.name),
                    f"Attach UNIQUE constraint {uq.name} via index",
                    separate_tx=True,
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                ),
            )
        ddl = RustCompiledDdl.add_unique(
            eff, bare, uq.name, list(uq.columns), nulls_not_distinct=uq.nulls_not_distinct
        )
        return (self._step(ddl, f"Add UNIQUE constraint {uq.name}"),)

    def reverse(self, before: SchemaSnapshot) -> tuple[DropConstraint]:
        del before
        return (
            DropConstraint(
                table=self.table, name=self.unique.name, constraint_kind=ConstraintKind.UNIQUE
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddPrimaryKey(_TableOp):
    op_kind: ClassVar[str] = "add_primary_key"
    table: str
    name: str
    columns: tuple[str, ...]

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AddPrimaryKey:
        return cls(
            table=req_str(data, "table"),
            name=req_str(data, "name"),
            columns=req_str_tuple(data, "columns"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        col_set = set(self.columns)
        if missing := col_set - set(tbl.column_map()):
            raise MigrationError(
                f"Cannot apply add_primary_key on {self.table}: missing columns {sorted(missing)}"
            )
        new_cols = tuple(
            replace(c, primary_key=True, nullable=False) if c.name in col_set else c
            for c in tbl.columns
        )
        return with_table(snapshot, replace(tbl, columns=new_cols))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset(
            {dep("unique", eff, bare, uq_cols_key(self.columns)), dep("pk", eff, bare)}
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("pk", eff, bare),
                dep_absent("constraint", eff, bare, self.name),
                *(dep("col", eff, bare, c) for c in self.columns),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.add_primary_key(eff, bare, self.name, list(self.columns))
        return (
            self._step(
                ddl,
                f"Add PRIMARY KEY {self.name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=not ctx.is_new_table,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[DropConstraint | DropNotNull, ...]:
        ops: list[DropConstraint | DropNotNull] = [
            DropConstraint(table=self.table, name=self.name, constraint_kind=ConstraintKind.PK)
        ]
        if (tbl := lookup_before_table(before, self.table)) is not None:
            col_map = tbl.column_map()
            for col_name in self.columns:
                if (col := col_map.get(col_name)) is not None and col.nullable:
                    ops.append(DropNotNull(table=self.table, column=col_name))
        return tuple(ops)


@dataclass(frozen=True, kw_only=True, slots=True)
class AddTemporalConstraint(_TableOp):
    op_kind: ClassVar[str] = "add_temporal_constraint"
    table: str
    temporal: TemporalSnapshot

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AddTemporalConstraint:
        return cls(
            table=req_str(data, "table"),
            temporal=TemporalSnapshot.from_dict(req_mapping(data, "temporal")),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        tcs = tuple(sorted((*tbl.temporal_constraints, self.temporal), key=lambda x: x.name))
        return with_table(snapshot, replace(tbl, temporal_constraints=tcs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.temporal.name, self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        tc = self.temporal
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("constraint", eff, bare, tc.name),
                *(dep("col", eff, bare, c) for c in (*tc.columns, tc.range_column)),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        tc = self.temporal
        ddl = RustCompiledDdl.add_temporal_constraint(
            eff, bare, tc.name, list(tc.columns), tc.range_column, tc.is_primary_key
        )
        return (self._step(ddl, f"Add temporal constraint {tc.name} on {bare}", retry=True),)

    def reverse(self, before: SchemaSnapshot) -> tuple[DropConstraint]:
        del before
        return (
            DropConstraint(
                table=self.table,
                name=self.temporal.name,
                constraint_kind=ConstraintKind.TEMPORAL,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropConstraint(_TableOp):
    op_kind: ClassVar[str] = "drop_constraint"
    table: str
    name: str
    constraint_kind: ConstraintKind = ConstraintKind.UNKNOWN
    schema: str | None = None

    def __post_init__(self) -> None:
        _require_enum(self.constraint_kind, ConstraintKind, param="constraint_kind")

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropConstraint:
        return cls(
            table=req_str(data, "table"),
            name=req_str(data, "name"),
            constraint_kind=req_enum(
                data, "constraint_kind", ConstraintKind, default=ConstraintKind.UNKNOWN
            ),
            schema=opt_str(data, "schema"),
        )

    def _is_pk_name(self, pk_name: str | None) -> bool:
        return (
            self.constraint_kind is ConstraintKind.PK
            or pk_name == self.name
            or self.name.endswith("_pkey")
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind, schema=self.schema)
        updated = replace(
            tbl,
            foreign_keys=tuple(f for f in tbl.foreign_keys if f.name != self.name),
            unique_constraints=tuple(u for u in tbl.unique_constraints if u.name != self.name),
            checks=tuple(c for c in tbl.checks if c.name != self.name),
            temporal_constraints=tuple(t for t in tbl.temporal_constraints if t.name != self.name),
        )
        if updated == tbl:
            if self._is_pk_name(tbl.primary_key_name) and any(c.primary_key for c in tbl.columns):
                updated = replace(
                    tbl,
                    columns=tuple(replace(c, primary_key=False) for c in tbl.columns),
                    primary_key_columns=(),
                    primary_key_name=None,
                )
            else:
                raise MigrationError(
                    f"Cannot apply drop_constraint: constraint {self.name!r} not found on "
                    f"{self.table!r}"
                )
        return with_table(snapshot, updated)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            hazard(
                HazardLevel.BREAKING,
                "drop_constraint",
                self.table,
                f"Dropping {self.constraint_kind.upper()} constraint {self.name!r} on "
                f"{self.table!r} removes database-enforced integrity.",
                "Verify no consumers rely on this constraint or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        out = {dep_absent("constraint", eff, bare, self.name)}
        if current is None:
            return frozenset(out)
        tbl = current.tables.get(resolve_table_key(current, self.table, self.schema))
        if tbl is None:
            return frozenset(out)
        for fk in tbl.foreign_keys:
            if fk.name == self.name:
                out.add(dep_absent("incoming_fk", fk.ref_schema or eff, fk.ref_table))
                out.update(dep_absent("col_dep", eff, bare, c) for c in fk.columns)
        for uq in tbl.unique_constraints:
            if uq.name == self.name:
                out.update(dep_absent("col_dep", eff, bare, c) for c in uq.columns)
        if self._is_pk_name(tbl.primary_key_name):
            out.add(dep_absent("pk", eff, bare))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        if self._is_pk_name(None):
            eff, bare = split_table(self.table, schema, self.schema)
            return frozenset({dep_absent("incoming_fk", eff, bare)})
        return frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema, self.schema)
        ddl = RustCompiledDdl.drop_constraint(eff, bare, self.name)
        return (
            self._step(
                ddl,
                f"Drop constraint {self.name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )

    def reverse(
        self, before: SchemaSnapshot
    ) -> tuple[
        AddForeignKey | AddUnique | AddCheck | AddTemporalConstraint | AddPrimaryKey | SetNotNull
    ]:
        tbl = require_before_table(before, self.table, self.op_kind, schema=self.schema)
        if (fk := next((f for f in tbl.foreign_keys if f.name == self.name), None)) is not None:
            return (AddForeignKey(table=self.table, fk=fk, schema=self.schema),)
        if (
            uq := next((u for u in tbl.unique_constraints if u.name == self.name), None)
        ) is not None:
            return (AddUnique(table=self.table, unique=uq),)
        if (ck := next((c for c in tbl.checks if c.name == self.name), None)) is not None:
            return (AddCheck(table=self.table, check=ck),)
        if (
            tc := next((t for t in tbl.temporal_constraints if t.name == self.name), None)
        ) is not None:
            return (AddTemporalConstraint(table=self.table, temporal=tc),)
        if self._is_pk_name(tbl.primary_key_name) and (pk_cols := tbl.pk_columns()):
            return (AddPrimaryKey(table=self.table, name=self.name, columns=pk_cols),)
        if (
            nn_col := next((c for c in tbl.columns if c.not_null_constraint == self.name), None)
        ) is not None:
            return (SetNotNull(table=self.table, column=nn_col.name, constraint_name=self.name),)
        raise IrreversibleMigrationError(
            f"Cannot reverse 'drop_constraint': constraint {self.name!r} not found on "
            f"{self.table!r} in before snapshot."
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ValidateConstraint(_TableOp):
    op_kind: ClassVar[str] = "validate_constraint"
    table: str
    name: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> ValidateConstraint:
        return cls(table=req_str(data, "table"), name=req_str(data, "name"))

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        return with_table(
            snapshot,
            replace(
                tbl,
                columns=tuple(
                    replace(c, not_null_validated=True) if c.not_null_constraint == self.name else c
                    for c in tbl.columns
                ),
                foreign_keys=tuple(
                    replace(f, validated=True) if f.name == self.name else f
                    for f in tbl.foreign_keys
                ),
                checks=tuple(
                    replace(c, validated=True) if c.name == self.name else c for c in tbl.checks
                ),
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.validate_constraint(eff, bare, self.name)
        return (
            self._step(
                ddl,
                f"Validate constraint {self.name} on {bare}",
                separate_tx=True,
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[()]:
        del before
        return ()


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterConstraintEnforced(_TableOp):
    op_kind: ClassVar[str] = "alter_constraint_enforced"
    table: str
    name: str
    enforced: bool

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AlterConstraintEnforced:
        return cls(
            table=req_str(data, "table"),
            name=req_str(data, "name"),
            enforced=req_bool(data, "enforced"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        if not any(c.name == self.name for c in (*tbl.foreign_keys, *tbl.checks)):
            raise MigrationError(
                f"Cannot apply alter_constraint_enforced: constraint {self.name!r} "
                f"not found on {self.table!r}"
            )
        return with_table(
            snapshot,
            replace(
                tbl,
                foreign_keys=tuple(
                    replace(f, enforced=self.enforced, validated=self.enforced)
                    if f.name == self.name
                    else f
                    for f in tbl.foreign_keys
                ),
                checks=tuple(
                    replace(c, enforced=self.enforced, validated=self.enforced)
                    if c.name == self.name
                    else c
                    for c in tbl.checks
                ),
            ),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if self.enforced:
            return ()
        return (
            hazard(
                HazardLevel.BREAKING,
                "disable_constraint_enforcement",
                self.table,
                f"Altering constraint {self.name!r} on {self.table!r} to NOT ENFORCED "
                "disables database-enforced integrity.",
                "Pass allow_breaking=True if unenforced metadata-only constraints are intended.",
            ),
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.alter_constraint_enforced(eff, bare, self.name, self.enforced)
        mode = "ENFORCED" if self.enforced else "NOT ENFORCED"
        return (
            self._step(
                ddl,
                f"Alter constraint {self.name} on {bare} to {mode}",
                hazard=HazardLevel.LOCK_SENSITIVE if self.enforced else HazardLevel.BREAKING,
                retry=True,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[AlterConstraintEnforced, ...]:
        tbl = lookup_before_table(before, self.table)
        matched = (
            next((c for c in (*tbl.foreign_keys, *tbl.checks) if c.name == self.name), None)
            if tbl is not None
            else None
        )
        prev = matched.enforced if matched is not None else (not self.enforced)
        if prev == self.enforced:
            return ()
        return (AlterConstraintEnforced(table=self.table, name=self.name, enforced=prev),)
