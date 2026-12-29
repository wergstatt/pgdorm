"""Positive model-schema fixtures covering read-only underscore columns, aliases, defaults, and DTOs."""

from typing import Protocol

import pgdorm as pgd


class SlottedMethodMixin:
    __slots__ = ()

    def upper_label(self) -> str:
        return getattr(self, "label", "").upper()


class HasLabelProto(Protocol):
    label: pgd.Col[str]


class ExternalDoc(pgd.Table, schema="ext", read_only=True):
    external_doc_id: pgd.Col[int] = pgd.pk()
    _version: pgd.Col[int]


class ExternalDocNote(pgd.Table, schema="ext"):
    external_doc_note_id: pgd.Col[int] = pgd.pk()
    external_doc_id: pgd.Col[int] = pgd.logical_fk(ExternalDoc)
    body: pgd.Col[str]


class PythonDunderTable(pgd.Table, schema="ext"):
    """Standard Python dunders stay accepted."""

    __test__ = False

    python_dunder_table_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str]

    def __str__(self) -> str:
        return f"PythonDunderTable:{self.label}"


class SlottedMixinTable[T](SlottedMethodMixin, pgd.Table, schema="ext"):
    slotted_mixin_table_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str]


# Exactly 63-byte column, table, constraint, and index names (ASCII + 2-byte UTF-8)
class MaxLenBoundaryTable(pgd.Table, schema="ext"):
    max_len_boundary_table_id: pgd.Col[int] = pgd.pk()
    aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa: pgd.Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Unique(
                cls.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,
                name="u" * 63,
            ),
            pgd.Index(
                cls.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,
                name="ä" * 31 + "x",
            ),
        )


class ReadOnlyUtf8Boundary(pgd.Table, schema="ext", read_only=True):
    read_only_utf8_boundary_id: pgd.Col[int] = pgd.pk()
    äääääääääääääääääääääääääääääääx: pgd.Col[str]


class ModelAlias(pgd.Table, schema="ext"):
    model_alias_id: pgd.Col[int] = pgd.pk()
    alias: pgd.Col[str]  # ty: ignore[incompatible-attribute-override]
    target_version: pgd.Col[int]


class PlainDefaultTask(pgd.Table, schema="ext"):
    plain_default_task_id: pgd.Col[int] = pgd.pk()
    status: pgd.Col[str] = "new"  # ty: ignore[invalid-assignment]
    priority: pgd.Col[int] = 1  # ty: ignore[invalid-assignment]
    note: pgd.Col[str | None] = None  # ty: ignore[invalid-assignment]


TENANT_ID_SETTING = pgd.setting("app.tenant_id", int)


class TenantScopedNote(pgd.Table, schema="ext"):
    tenant_scoped_note_id: pgd.Col[int] = pgd.pk()
    slug: pgd.Col[str] = pgd.col(unique=True)
    body: pgd.Col[str]
    tenant_id: pgd.Col[int] = pgd.col(default=TENANT_ID_SETTING.current())






