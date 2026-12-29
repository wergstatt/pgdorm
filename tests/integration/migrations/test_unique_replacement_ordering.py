"""Live PostgreSQL tests for build-before-drop ordering on replaced unique and normal indexes."""

import asyncio
import importlib
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.runtime import UniqueViolationError
from pgdorm.testing import TestDB

pytestmark = pytest.mark.integration


def _load_room_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mod_name: str, *, partial: bool
) -> Any:
    if not partial:
        body = (
            "import pgdorm as pgd\n\n"
            'class CodeRoom(pgd.Table, schema="public"):\n'
            "    code_room_id: pgd.Col[int] = pgd.pk()\n"
            "    code: pgd.Col[str] = pgd.col(unique=True)\n"
            "    wing: pgd.Col[str] = pgd.col(default='north')\n"
            "    active: pgd.Col[bool] = pgd.col(default=True)\n\n"
            "    @classmethod\n"
            "    def __constraints__(cls):\n"
            "        return (pgd.Index(cls.wing),)\n"
        )
    else:
        body = (
            "import pgdorm as pgd\n\n"
            'class CodeRoom(pgd.Table, schema="public"):\n'
            "    code_room_id: pgd.Col[int] = pgd.pk()\n"
            "    code: pgd.Col[str]\n"
            "    wing: pgd.Col[str] = pgd.col(default='north')\n"
            "    active: pgd.Col[bool] = pgd.col(default=True)\n\n"
            "    @classmethod\n"
            "    def __constraints__(cls):\n"
            "        return (\n"
            "            pgd.Index(cls.code, unique=True, where=cls.active.is_true()),\n"
            "            pgd.Index(cls.wing, cls.active),\n"
            "        )\n"
        )
    (tmp_path / f"{mod_name}.py").write_text(body, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module(mod_name)


async def test_replacing_unique_rule_and_normal_index_builds_new_before_dropping_old(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_v1_name = "unique_replace_room_v1"
    mod_v2_name = "unique_replace_room_v2"
    try:
        mod_v1 = _load_room_version(tmp_path, monkeypatch, mod_v1_name, partial=False)
        mod_v2 = _load_room_version(tmp_path, monkeypatch, mod_v2_name, partial=True)

        await pgdm.sync_schema(pg_db, (mod_v1.CodeRoom,), title="init_room")
        await pg_db.insert(mod_v1.CodeRoom(code="A-101", wing="north", active=True))

        # Plan must create BOTH the new partial unique index and the new normal index BEFORE
        # dropping the old unique constraint and old normal index.
        plan = await pgdm.plan_migration(pg_db, (mod_v2.CodeRoom,))
        kinds = [op.op_kind for op in plan.ops]
        create_indices = [i for i, k in enumerate(kinds) if k == "create_index"]
        drop_indices = [i for i, k in enumerate(kinds) if k in ("drop_constraint", "drop_index")]
        assert len(create_indices) == 2
        assert len(drop_indices) == 2
        assert max(create_indices) < min(drop_indices), kinds

        # Continuously attempt duplicate active inserts from a concurrent writer pool while
        # sync_schema replaces the unique rule online. Zero duplicates forbidden by both rules
        # may ever be accepted.
        writer_pool = await pgd.Pool.connect(pg_db.dsn, max_size=2)
        stop = asyncio.Event()
        accepted_dups = 0
        attempts = 0

        async def _hammer_duplicates() -> None:
            nonlocal accepted_dups, attempts
            while not stop.is_set():
                attempts += 1
                try:
                    await writer_pool.insert(
                        mod_v2.CodeRoom(code="A-101", wing="north", active=True)
                    )
                    accepted_dups += 1
                except UniqueViolationError:
                    pass
                await asyncio.sleep(0)

        writer_task = asyncio.create_task(_hammer_duplicates())
        try:
            # Let writer run before, during, and after the online migration
            await asyncio.sleep(0.02)
            pol = pgdm.MigrationPolicy(online=True, allow_breaking=True)
            await pgdm.sync_schema(pg_db, (mod_v2.CodeRoom,), title="replace_unique", policy=pol)
            await asyncio.sleep(0.02)
        finally:
            stop.set()
            await writer_task
            await writer_pool.close()

        assert attempts > 0
        assert accepted_dups == 0

        # Active rows with code='A-101' still number exactly 1
        active_rows = await pg_db.all(
            pgd.select(mod_v2.CodeRoom).where(
                mod_v2.CodeRoom.code == "A-101", mod_v2.CodeRoom.active.is_true()
            )
        )
        assert len(active_rows) == 1

        # Inactive duplicate is now allowed under the new partial unique rule
        await pg_db.insert(mod_v2.CodeRoom(code="A-101", wing="north", active=False))
        # Final plan is empty
        assert (await pgdm.plan_migration(pg_db, (mod_v2.CodeRoom,))).is_empty
    finally:
        sys.modules.pop(mod_v1_name, None)
        sys.modules.pop(mod_v2_name, None)
