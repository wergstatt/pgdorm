"""Rung 7: Real LangGraph StateGraph workflows running on pgdorm via `PgdormCheckpointSaver`."""

import operator
from pathlib import Path
from typing import Annotated, TypedDict

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import Checkpoint, CheckpointMetadata
from langgraph.graph import END, START, StateGraph

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.langgraph.saver import PgdormCheckpointSaver
from tests.test_support.ladder import error_text, record, schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]

CASE = Path(__file__).parent


class AgentState(TypedDict):
    messages: Annotated[list[str], operator.add]
    steps: int


def _plan(state: AgentState) -> dict[str, object]:
    return {"messages": [f"plan:{state['steps']}"], "steps": state["steps"] + 1}


def _execute(state: AgentState) -> dict[str, object]:
    return {"messages": [f"exec:{state['steps']}"], "steps": state["steps"] + 1}


class _RttCounter:
    def __init__(self) -> None:
        self.rtts = 0

    def reset(self) -> None:
        self.rtts = 0

    def on_flush(self, event: pg.WireFlushInfo) -> None:
        _ = event
        self.rtts += 1


@pytest.mark.asyncio
async def test_7_their_code(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Compile and run a real LangGraph StateGraph with 1-RTT aput and zero-N+1 history."""
    builder = StateGraph(AgentState)  # ty: ignore[invalid-argument-type]
    builder.add_node("plan", _plan)
    builder.add_node("execute", _execute)
    builder.add_edge(START, "plan")
    builder.add_edge("plan", "execute")
    builder.add_edge("execute", END)

    counter = _RttCounter()
    outcome: dict[str, object]
    try:
        async with schema_pool(pg_info, pg_db.schema) as pool:
            saver = PgdormCheckpointSaver(pool)
            await saver.setup()
            graph = builder.compile(checkpointer=saver)

            cfg_a: RunnableConfig = {"configurable": {"thread_id": "thread-a"}}
            cfg_b: RunnableConfig = {"configurable": {"thread_id": "thread-b"}}

            # Turn 1 on thread-a: starts at steps=0 -> plan(0->1) -> execute(1->2).
            res1 = await graph.ainvoke({"messages": ["hi"], "steps": 0}, config=cfg_a)
            assert res1["steps"] == 2
            assert res1["messages"] == ["hi", "plan:0", "exec:1"]

            # Turn 2 on thread-a: resumes from persisted pgdorm checkpoint (steps=2 -> 4).
            res2 = await graph.ainvoke({"messages": ["next"], "steps": res1["steps"]}, config=cfg_a)
            assert res2["steps"] == 4
            assert res2["messages"] == ["hi", "plan:0", "exec:1", "next", "plan:2", "exec:3"]

            # Turn 3 on thread-a: builds 6+ checkpoints for zero-N+1 history proof.
            res3 = await graph.ainvoke(
                {"messages": ["third"], "steps": res2["steps"]}, config=cfg_a
            )
            assert res3["steps"] == 6

            # Thread isolation: thread-b starts fresh at steps=0.
            res_b = await graph.ainvoke({"messages": ["other"], "steps": 0}, config=cfg_b)
            assert res_b["steps"] == 2
            assert res_b["messages"] == ["other", "plan:0", "exec:1"]

            # RTT proofs via TelemetryHook.
            pool.set_telemetry(counter)
            try:
                # 1-RTT aput with multi-channel state (UNNEST blobs + composite-PK upsert + COMMIT).
                counter.reset()
                multi_cp: Checkpoint = {
                    "v": 1,
                    "id": "rtt-probe-1",
                    "ts": "2026-01-01T00:00:00+00:00",
                    "channel_values": {"messages": ["a", "b"], "steps": 99},
                    "channel_versions": {"messages": 1, "steps": 1},
                    "versions_seen": {},
                    "updated_channels": None,
                }
                multi_meta: CheckpointMetadata = {"source": "loop", "step": 99, "parents": {}}
                saved_probe = await saver.aput(
                    {"configurable": {"thread_id": "rtt-thread", "checkpoint_ns": ""}},
                    multi_cp,
                    multi_meta,
                    {"messages": 1, "steps": 1},
                )
                aput_rtts = counter.rtts
                assert aput_rtts == 1

                # 1-RTT aget_tuple when checkpoint_id is specified.
                counter.reset()
                fetched = await saver.aget_tuple(saved_probe)
                aget_rtts = counter.rtts
                assert fetched is not None
                assert fetched.checkpoint["channel_values"] == {
                    "messages": ["a", "b"],
                    "steps": 99,
                }
                assert aget_rtts == 1

                # Zero-N+1 aget_state_history across 6+ steps: <= 2 RTTs total.
                counter.reset()
                history = [snap async for snap in graph.aget_state_history(cfg_a)]
                history_rtts = counter.rtts
                assert len(history) >= 6
                assert history[0].values["steps"] == 6
                assert history_rtts <= 2
            finally:
                pool.set_telemetry(None)

            outcome = {
                "status": "pass",
                "tasks_run": [
                    "turn1:thread-a",
                    "turn2:thread-a (resumed)",
                    "turn3:thread-a (resumed)",
                    "turn1:thread-b",
                ],
                "checkpoints_saved": len(history),
                "aput_rtts": aput_rtts,
                "aget_tuple_rtts": aget_rtts,
                "history_rtts": history_rtts,
                "saver_methods_called": sorted(set(saver.calls)),
            }
    except Exception as exc:
        outcome = {"status": "fail", "detail": error_text(exc, pg_db.schema)}
    record(CASE / "__captured__" / "ladder", "7_their_code", outcome, request)
