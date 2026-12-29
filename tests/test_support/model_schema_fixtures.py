"""Positive model-schema fixtures covering read-only underscore columns, aliases, defaults, and DTOs."""

import pgdorm as pgd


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

