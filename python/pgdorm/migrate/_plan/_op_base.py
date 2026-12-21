"""Base migration operation classes, compile context, dependencies, and hazards."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    PG_MAX_IDENT_BYTES,
    DdlAction,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    clamp_pg_ident,
)
from pgdorm.migrate._plan._op_refs import (
    NORM_TO_WIRE_TYPE,
    ColumnRef,
    TableRef,
    as_str,
    col_spec,
    compile_policy_expr,
    expr_referenced_columns,
    fk_spec,
    index_ddl_spec,
    index_include,
    index_opclasses,
    is_safe_type_widening,
    is_volatile_default,
    normalize_index_order,
    parse_seed_pk,
    resolve_column_ref,
    resolve_table_key,
    resolve_table_ref,
    split_table,
    uq_cols_key,
)
from pgdorm.migrate.enums import DependencyState

__all__ = [
    "NORM_TO_WIRE_TYPE",
    "ColumnRef",
    "CompileContext",
    "OperationDependency",
    "TableRef",
    "_BaseOp",
    "_ColumnOp",
    "_TableOp",
    "as_str",
    "col_spec",
    "compile_policy_expr",
    "dep",
    "dep_absent",
    "expr_referenced_columns",
    "fk_spec",
    "hazard",
    "ident_len_hazards",
    "index_ddl_spec",
    "index_include",
    "index_opclasses",
    "is_safe_type_widening",
    "is_volatile_default",
    "max_hazard_level",
    "normalize_index_order",
    "parse_seed_pk",
    "resolve_column_ref",
    "resolve_table_key",
    "resolve_table_ref",
    "split_table",
    "uq_cols_key",
]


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


def max_hazard_level(hazards: tuple[MigrationHazard, ...]) -> HazardLevel:
    return max((h.level for h in hazards), default=HazardLevel.SAFE)


class _BaseOp:
    __slots__ = ()
    op_kind: ClassVar[str]

    @property
    def target_table(self) -> str | None:
        return None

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
    table: TableRef

    def __post_init__(self) -> None:
        object.__setattr__(self, "table", resolve_table_ref(self.table))

    def _table_str(self) -> str:
        assert isinstance(self.table, str)
        return self.table

    @property
    def target_table(self) -> str | None:
        raw = self._table_str()
        schema = getattr(self, "schema", None)
        if isinstance(schema, str) and schema:
            return f"{schema}.{raw.rsplit('.', 1)[-1]}"
        return raw

    def _bare_table(self) -> str:
        return self._table_str().rsplit(".", 1)[-1]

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
    column: ColumnRef

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(self, "column", resolve_column_ref(self.column, self._table_str()))

    def _col_str(self) -> str:
        assert isinstance(self.column, str)
        return self.column
