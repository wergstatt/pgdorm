"""LangGraph upstream behavioral conformance contract against live PG 18."""

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import Checkpoint, CheckpointMetadata

from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.langgraph.saver import PgdormCheckpointSaver
from tests.test_support.ladder import schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]


@pytest.mark.asyncio
async def test_langgraph_conformance_tuple_list_writes_isolation(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """LangGraph `BaseCheckpointSaver` contract: put, blobs, writes, tuple, list, isolation."""
    async with schema_pool(pg_info, pg_db.schema) as pool:
        saver = PgdormCheckpointSaver(pool)
        await saver.setup()

        # Pipe delimiter in thread_id proves composite PKs (no string-concatenated fake PK).
        cfg_a: RunnableConfig = {"configurable": {"thread_id": "t|alpha", "checkpoint_ns": ""}}
        cfg_b: RunnableConfig = {"configurable": {"thread_id": "t|beta", "checkpoint_ns": ""}}

        cp1: Checkpoint = {
            "v": 1,
            "id": "0001",
            "ts": "2026-01-01T00:00:00+00:00",
            "channel_values": {"step": 1, "messages": ["hello"]},
            "channel_versions": {"step": 1, "messages": 1},
            "versions_seen": {},
            "updated_channels": None,
        }
        cp2: Checkpoint = {
            "v": 1,
            "id": "0002",
            "ts": "2026-01-01T00:00:01+00:00",
            "channel_values": {"step": 2, "messages": ["hello", "world"]},
            "channel_versions": {"step": 2, "messages": 2},
            "versions_seen": {},
            "updated_channels": None,
        }
        meta1: CheckpointMetadata = {"source": "input", "step": 1, "parents": {}}
        meta2: CheckpointMetadata = {"source": "loop", "step": 2, "parents": {}}

        saved1 = await saver.aput(cfg_a, cp1, meta1, {"step": 1, "messages": 1})
        await saver.aput_writes(saved1, [("messages", "hello")], task_id="task-1")
        await saver.aput(saved1, cp2, meta2, {"step": 2, "messages": 2})

        latest = await saver.aget_tuple(cfg_a)
        assert latest is not None
        assert latest.checkpoint["id"] == "0002"
        assert latest.checkpoint["channel_values"] == {"step": 2, "messages": ["hello", "world"]}
        assert latest.parent_config is not None
        assert latest.parent_config["configurable"]["checkpoint_id"] == "0001"

        tup1 = await saver.aget_tuple(saved1)
        assert tup1 is not None
        assert tup1.checkpoint["channel_values"] == {"step": 1, "messages": ["hello"]}
        assert tup1.pending_writes == [("task-1", "messages", "hello")]

        items = [t async for t in saver.alist(cfg_a, limit=2)]
        assert [t.checkpoint["id"] for t in items] == ["0002", "0001"]
        assert items[0].checkpoint["channel_values"] == {"step": 2, "messages": ["hello", "world"]}
        assert items[1].pending_writes == [("task-1", "messages", "hello")]

        assert await saver.aget_tuple(cfg_b) is None
