"""Live PostgreSQL tests for partial, expression, opclass, INCLUDE, and ordered index sync."""

import importlib
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB

pytestmark = pytest.mark.integration


def _load_index_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mod_name: str) -> Any:
    (tmp_path / f"{mod_name}.py").write_text(
        "import pgdorm as pgd\n\n"
        'class Label(pgd.Table, schema="public"):\n'
        "    label_id: pgd.Col[int] = pgd.pk()\n"
        "    title: pgd.Col[str]\n"
        "    tag: pgd.Col[str | None] = pgd.col(default=None)\n"
        "    note: pgd.Col[str | None] = pgd.col(default=None)\n"
        "    priority: pgd.Col[int] = pgd.col(default=0)\n"
        "    template: pgd.Col[bool] = pgd.col(default=False)\n"
        "    archived: pgd.Col[bool] = pgd.col(default=False)\n\n"
        "    @classmethod\n"
        "    def __constraints__(cls):\n"
        "        return (\n"
        "            # Plain boolean partial unique index (PG renders `WHERE template`)\n"
        "            pgd.Index(cls.title, unique=True, where=cls.template),\n"
        "            # Negated boolean partial index (PG renders `WHERE (NOT archived)`)\n"
        "            pgd.Index(cls.title, where=~cls.archived),\n"
        "            # Expression with commas and quotes + opclass + INCLUDE\n"
        "            pgd.Index(\n"
        "                pgd.Index.col(\n"
        '                    pgd.func("lower", pgd.func("coalesce", cls.tag, "a, b\'s")),\n'
        '                    opclass="text_pattern_ops",\n'
        "                ),\n"
        "                include=(cls.note,),\n"
        "                where=cls.template,\n"
        "            ),\n"
        "            # All four sort orders\n"
        "            pgd.Index(\n"
        "                pgd.Index.asc(cls.priority),\n"
        "                pgd.Index.desc(cls.title),\n"
        "                pgd.Index.asc(cls.tag, nulls_first=True),\n"
        "                pgd.Index.desc(cls.note, nulls_last=True),\n"
        "            ),\n"
        "        )\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module(mod_name)


async def test_partial_boolean_expression_opclass_include_and_order_indexes_converge(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name = "index_introspection_convergence_models"
    try:
        mod = _load_index_models(tmp_path, monkeypatch, mod_name)
        tables = (mod.Label,)

        first = await pgdm.sync_schema(pg_db, tables, title="init_labels")
        assert first is not None

        plan = await pgdm.plan_migration(pg_db, tables)
        assert plan.is_empty, f"Expected empty plan after sync, got ops: {plan.ops!r}"

        second = await pgdm.sync_schema(pg_db, tables, title="noop_labels")
        assert second is None

        live = await pgdm.introspect_schema(pg_db)
        lbl = live.tables["label"]
        assert len(lbl.indexes) == 4
        assert any(
            ix.unique and ix.columns == ("title",) and ix.where_sql == "template"
            for ix in lbl.indexes
        )
        assert any(not ix.unique and ix.where_sql == "NOT archived" for ix in lbl.indexes)
    finally:
        sys.modules.pop(mod_name, None)
