"""Declarative table partition and lifecycle migration operations."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    _ToDictMixin,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    TableRef,
    _TableOp,
    dep,
    ident_len_hazards,
    resolve_table_ref,
    split_table,
)
from pgdorm.model import PartitionBounds, SchemaLintError, Table


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSpec(_ToDictMixin):
    """Serializable specification for a single child partition of a partitioned table."""

    name: str
    for_values: str | None = None
    is_default: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip() or "\x00" in self.name:
            raise ValueError("PartitionSpec requires a non-empty partition `name`.")
        object.__setattr__(self, "name", self.name.strip())
        if self.is_default:
            if self.for_values is not None:
                raise ValueError(
                    f"Default partition {self.name!r} cannot also specify `for_values`."
                )
        else:
            if not self.for_values or not self.for_values.strip():
                raise ValueError(
                    f"Non-default partition {self.name!r} requires non-empty `for_values`."
                )
            validate_sql_fragment(self.for_values, label=f"partition bounds on {self.name!r}")

    @classmethod
    def from_bounds(
        cls,
        name: str,
        bounds: PartitionBounds,
        *,
        expected_strategy: str | None = None,
    ) -> PartitionSpec:
        """Compile typed `PartitionBounds` into a serializable `PartitionSpec`."""
        if not isinstance(bounds, PartitionBounds):
            raise TypeError(
                "PartitionSpec.from_bounds() expected PartitionBounds, "
                f"got {type(bounds).__name__}."
            )
        for_values, is_default = bounds.to_sql(expected_strategy=expected_strategy)
        return cls(name=name, for_values=for_values, is_default=is_default)


type PartitionInput = PartitionSpec | tuple[str, PartitionBounds]


def _expected_partition_strategy(table: TableRef) -> str | None:
    if not (isinstance(table, type) and issubclass(table, Table) and table is not Table):
        return None
    part = table.__pg_partition_by__
    if part is None:
        raise SchemaLintError(
            f"CreatePartitions target {table.__name__!r} is not declared with `partition_by=`."
        )
    return str(part.strategy)


def _coerce_partition_specs(
    raw_specs: Sequence[PartitionInput], *, expected_strategy: str | None
) -> tuple[PartitionSpec, ...]:
    if isinstance(raw_specs, (str, bytes)) or not isinstance(raw_specs, Sequence):
        raise TypeError(
            "CreatePartitions(partitions=...) expects a sequence of PartitionSpec or "
            "(name, PartitionBounds) pairs."
        )
    out: list[PartitionSpec] = []
    seen: set[str] = set()
    for item in raw_specs:
        if isinstance(item, PartitionSpec):
            spec = item
        elif isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str):
            spec = PartitionSpec.from_bounds(item[0], item[1], expected_strategy=expected_strategy)
        else:
            raise TypeError(
                "CreatePartitions(partitions=...) entries must be PartitionSpec or "
                f"(str, PartitionBounds), got {type(item).__name__}."
            )
        if spec.name in seen:
            raise ValueError(f"Duplicate partition name {spec.name!r} in CreatePartitions.")
        seen.add(spec.name)
        out.append(spec)
    if not out:
        raise ValueError("CreatePartitions requires at least one partition specification.")
    return tuple(out)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreatePartitions(_TableOp):
    """Declaratively create one or more PostgreSQL child partitions on a partitioned table."""

    op_kind: ClassVar[str] = "create_partitions"
    table: TableRef
    partitions: tuple[PartitionSpec, ...]
    schema: str | None = None
    if_not_exists: bool = True

    def __init__(
        self,
        *,
        table: TableRef,
        partitions: Sequence[PartitionInput],
        schema: str | None = None,
        if_not_exists: bool = True,
    ) -> None:
        resolved = resolve_table_ref(table)
        expected_strategy = _expected_partition_strategy(table)
        if schema is not None and (not isinstance(schema, str) or not schema.strip()):
            raise ValueError("CreatePartitions(schema=...) must be a non-empty schema name.")
        specs = _coerce_partition_specs(partitions, expected_strategy=expected_strategy)
        object.__setattr__(self, "table", resolved)
        object.__setattr__(self, "partitions", specs)
        object.__setattr__(self, "schema", schema.strip() if schema is not None else None)
        object.__setattr__(self, "if_not_exists", bool(if_not_exists))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        tname = self._table_str()
        return tuple(h for spec in self.partitions for h in ident_len_hazards(spec.name, tname))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del current
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep("partition", eff, bare, spec.name) for spec in self.partitions})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        return tuple(
            self._step(
                RustCompiledDdl.create_partition(
                    eff,
                    bare,
                    spec.name,
                    for_values=spec.for_values,
                    is_default=spec.is_default,
                    if_not_exists=self.if_not_exists,
                ),
                f"Create partition {spec.name} of {bare}",
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
                hazard=HazardLevel.SAFE,
                retry=not ctx.is_new_table,
            )
            for spec in self.partitions
        )
