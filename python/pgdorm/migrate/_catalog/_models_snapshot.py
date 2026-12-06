from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import assert_never

import pgdorm.migrate._catalog._json_serde as _js
from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery
from pgdorm.migrate._catalog._hash import _HashProgrammables, compute_canonical_snapshot_hash
from pgdorm.migrate._catalog._json_serde import dataclass_to_json_dict
from pgdorm.migrate._catalog._models_objects import HazardLevel, LockMode, MigrationError
from pgdorm.migrate._catalog._models_programmable import (
    EnumSnapshot,
    FunctionSnapshot,
    SequenceSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
)
from pgdorm.migrate._catalog._models_table import TableSnapshot
from pgdorm.migrate._catalog._view_deps import ViewDependencySnapshot
from pgdorm.model import JsonObject, JsonValue
from pgdorm.runtime import Transaction

_as_mapping = _js.as_mapping
_as_mapping_seq = _js.as_mapping_seq
_str_tuple = _js.str_tuple


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot:
    schema: str
    tables: Mapping[str, TableSnapshot]
    schemas: tuple[str, ...] = ()
    view_dependencies: tuple[ViewDependencySnapshot, ...] = ()
    extensions: tuple[str, ...] = ()
    schema_comment: str | None = None
    functions: tuple[FunctionSnapshot, ...] = ()
    views: tuple[ViewSnapshot, ...] = ()
    triggers: tuple[TriggerSnapshot, ...] = ()
    sequences: tuple[SequenceSnapshot, ...] = ()
    enums: tuple[EnumSnapshot, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.tables, frozendict):
            object.__setattr__(self, "tables", frozendict(self.tables))

    def canonical_hash(self) -> str:
        """Return a deterministic SHA-256 hex digest over normalized catalog state."""
        return compute_canonical_snapshot_hash(
            schema=self.schema,
            schemas=self.schemas,
            tables=self.tables,
            extensions=self.extensions,
            programmables=_HashProgrammables(
                sequences=self.sequences,
                enums=self.enums,
                views=self.views,
                functions=self.functions,
                triggers=self.triggers,
            ),
        )

    @property
    def invalid_indexes(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (t, i.name) for t in sorted(self.tables) for i in self.tables[t].indexes if not i.valid
        )

    @property
    def unvalidated_constraints(self) -> tuple[tuple[str, str], ...]:
        found: list[tuple[str, str]] = []
        for tname in sorted(self.tables):
            tbl = self.tables[tname]
            found.extend(
                (tname, c.not_null_constraint)
                for c in tbl.columns
                if not c.not_null_validated and c.not_null_constraint
            )
            found.extend((tname, fk.name) for fk in tbl.foreign_keys if not fk.validated)
            found.extend((tname, ck.name) for ck in tbl.checks if not ck.validated)
        return tuple(found)

    def to_dict(self) -> JsonObject:
        # Omit empty `extensions` / `schemas` so single-schema snapshots keep their old format.
        out = dataclass_to_json_dict(self)
        omit = {
            k
            for k, v in (
                ("extensions", self.extensions),
                ("schemas", self.schemas),
                ("schema_comment", self.schema_comment),
                ("functions", self.functions),
                ("views", self.views),
                ("triggers", self.triggers),
                ("sequences", self.sequences),
                ("enums", self.enums),
            )
            if not v
        }
        return {k: v for k, v in out.items() if k not in omit} if omit else out

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SchemaSnapshot:
        raw_tables = _as_mapping(data.get("tables", {}), "tables")
        raw_vdeps = _as_mapping_seq(data.get("view_dependencies", ()), "view_dependencies")
        tables = {
            k: TableSnapshot.from_dict(_as_mapping(v, f"tables[{k!r}]"))
            for k, v in sorted(raw_tables.items())
        }
        vdeps = tuple(ViewDependencySnapshot.from_dict(d) for d in raw_vdeps)
        exts, schema = _str_tuple(data.get("extensions", [])), str(data.get("schema", "public"))
        schemas = _str_tuple(data.get("schemas", []))
        raw_sc = data.get("schema_comment")
        schema_comment = str(raw_sc) if raw_sc is not None else None
        funcs = tuple(
            FunctionSnapshot.from_dict(d)
            for d in _as_mapping_seq(data.get("functions", ()), "functions")
        )
        views = tuple(
            ViewSnapshot.from_dict(d) for d in _as_mapping_seq(data.get("views", ()), "views")
        )
        trgs = tuple(
            TriggerSnapshot.from_dict(d)
            for d in _as_mapping_seq(data.get("triggers", ()), "triggers")
        )
        seqs = tuple(
            SequenceSnapshot.from_dict(d)
            for d in _as_mapping_seq(data.get("sequences", ()), "sequences")
        )
        enums = tuple(
            EnumSnapshot.from_dict(d) for d in _as_mapping_seq(data.get("enums", ()), "enums")
        )
        return cls(
            schema=schema,
            schemas=schemas,
            tables=tables,
            view_dependencies=vdeps,
            extensions=exts,
            schema_comment=schema_comment,
            functions=funcs,
            views=views,
            triggers=trgs,
            sequences=seqs,
            enums=enums,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationHazard:
    level: HazardLevel
    code: str
    table: str | None = None
    message: str
    suggestion: str | None = None


class UnsafeMigrationError(MigrationError):
    def __init__(self, message: str, *, hazards: tuple[MigrationHazard, ...]) -> None:
        super().__init__(message)
        self.hazards = hazards


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlAction:
    ddl: RustCompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryAction:
    query: RustCompiledQuery


@dataclass(frozen=True, kw_only=True, slots=True)
class PythonAction:
    name: str
    fn: Callable[[Transaction], Awaitable[None]]


type StepAction = DdlAction | QueryAction | PythonAction


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationStep:
    action: StepAction
    description: str
    op_kind: str
    target_table: str | None = None
    transactional: bool = True
    separate_tx: bool = False
    lock_mode: LockMode = LockMode.NONE
    hazard_level: HazardLevel = HazardLevel.SAFE
    retry_on_lock_timeout: bool = False

    @property
    def sql(self) -> str | None:
        match self.action:
            case DdlAction(ddl=d):
                return d.sql
            case QueryAction(query=q):
                return q.sql
            case PythonAction():
                return None
            case _:
                assert_never(self.action)


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftItem:
    kind: str
    table: str
    detail: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftReport:
    schema: str
    items: tuple[DriftItem, ...]
    invalid_indexes: tuple[tuple[str, str], ...] = ()
    unvalidated_constraints: tuple[tuple[str, str], ...] = ()
    has_baseline: bool = True

    @property
    def in_sync(self) -> bool:
        return not (self.items or self.invalid_indexes or self.unvalidated_constraints)


class DriftError(MigrationError):
    def __init__(self, message: str, *, report: DriftReport) -> None:
        super().__init__(message)
        self.report = report
