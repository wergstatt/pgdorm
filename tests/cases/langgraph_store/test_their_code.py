"""Rung 7: Real LangGraph StateGraph with `BaseStore` long-term memory & 1-RTT fused `abatch`."""

import operator
from pathlib import Path
from typing import Annotated, TypedDict

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore, GetOp, Item, ListNamespacesOp, PutOp, SearchOp

from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.langgraph_store.store import PgdormStore
from tests.test_support.ladder import error_text, record, schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]

CASE = Path(__file__).parent


class MemoryState(TypedDict):
    user_id: str
    note: str
    recalled: Annotated[list[str], operator.add]


async def _remember(state: MemoryState, *, store: BaseStore) -> dict[str, object]:
    ns = ("users", state["user_id"], "memories")
    await store.aput(ns, f"note:{len(state['recalled'])}", {"text": state["note"]})
    return {}


async def _recall(state: MemoryState, *, store: BaseStore) -> dict[str, object]:
    ns = ("users", state["user_id"], "memories")
    items = await store.asearch(ns, limit=10)
    return {"recalled": [str(item.value["text"]) for item in items]}


async def test_7_their_code(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Run a real LangGraph StateGraph with `store=PgdormStore` and prove 1-RTT fused `abatch`."""
    builder = StateGraph(MemoryState)  # ty: ignore[invalid-argument-type]
    builder.add_node("remember", _remember)
    builder.add_node("recall", _recall)
    builder.add_edge(START, "remember")
    builder.add_edge("remember", "recall")
    builder.add_edge("recall", END)

    outcome: dict[str, object]
    try:
        async with schema_pool(pg_info, pg_db.schema) as pool:
            store = PgdormStore(pool)
            await store.setup()
            graph = builder.compile(store=store)

            cfg: RunnableConfig = {"configurable": {"thread_id": "mem-1"}}
            res1 = await graph.ainvoke(
                {"user_id": "alice", "note": "likes espresso", "recalled": []}, config=cfg
            )
            assert res1["recalled"] == ["likes espresso"]

            res2 = await graph.ainvoke(
                {"user_id": "alice", "note": "german keyboard", "recalled": res1["recalled"]},
                config=cfg,
            )
            assert "likes espresso" in res2["recalled"]
            assert "german keyboard" in res2["recalled"]

            # Hero Moment: fuse 3 PutOps + GetOp + SearchOp + ListNamespacesOp in 1 RTT!
            async with pool.trace() as tr:
                batch_res = await store.abatch(
                    [
                        PutOp(("users", "bob", "memories"), "m1", {"text": "prefers tea"}),
                        PutOp(("users", "bob", "memories"), "m2", {"text": "uses vim"}),
                        PutOp(("users", "carol", "memories"), "m1", {"text": "writes rust"}),
                        GetOp(("users", "bob", "memories"), "m1"),
                        SearchOp(("users", "bob"), limit=10, offset=0),
                        ListNamespacesOp(max_depth=2, limit=10, offset=0),
                    ]
                )
            abatch_rtts = tr.rtts
            assert abatch_rtts == 1
            assert isinstance(batch_res[3], Item)
            assert batch_res[3].value == {"text": "prefers tea"}
            assert isinstance(batch_res[4], list)
            assert len(batch_res[4]) == 2
            assert isinstance(batch_res[5], list)
            assert ("users", "bob") in batch_res[5]
            assert ("users", "carol") in batch_res[5]

            outcome = {
                "status": "pass",
                "tasks_run": [
                    "stategraph:remember+recall(alice#1)",
                    "stategraph:remember+recall(alice#2)",
                    "abatch:3xPutOp+GetOp+SearchOp+ListNamespacesOp",
                ],
                "abatch_rtts": abatch_rtts,
                "store_methods_called": sorted(set(store.calls)),
            }
    except Exception as exc:
        outcome = {"status": "fail", "detail": error_text(exc, pg_db.schema)}
    record(CASE / "__captured__" / "ladder", "7_their_code", outcome, request)
