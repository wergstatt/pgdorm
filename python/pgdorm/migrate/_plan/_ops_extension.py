from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import create_extension_ddl
from pgdorm.migrate._catalog import LockMode, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import CompileContext, _BaseOp
from pgdorm.model import EXTENSION_SCHEMA


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateExtension(_BaseOp):
    """Install a database-wide extension the schema needs; never dropped by pgdorm."""

    op_kind: ClassVar[str] = "create_extension"
    name: str
    schema: str = EXTENSION_SCHEMA

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return replace(snapshot, extensions=tuple(sorted({*snapshot.extensions, self.name})))

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = create_extension_ddl(self.name, self.schema)
        return (self._step(ddl, f"Create extension {self.name}", lock=LockMode.NONE),)


def extension_ops(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[CreateExtension]:
    # Create-only: extensions are shared by every schema in the database, so missing ones are
    # added and extra ones (plpgsql, ...) are left alone instead of being reported or dropped.
    return [CreateExtension(name=n) for n in desired.extensions if n not in current.extensions]
