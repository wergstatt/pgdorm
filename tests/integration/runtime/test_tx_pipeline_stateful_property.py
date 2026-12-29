"""Live-PG 18/19 Hypothesis stateful RuleBasedStateMachine for tx, savepoints, and pipelines."""

import asyncio
from typing import Any

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)

import pgdorm as pgd
from pgdorm.testing import TestDB, assert_wire
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

_CODE_ST = st.sampled_from(["R0", "R1", "R2", "R3", "R4", "R5"])
_NAME_ST = st.sampled_from(["Alpha", "Beta", "Gamma", "Delta", "Epsilon"])


class _AbortSentinelError(Exception):
    """Sentinel exception to force explicit transaction or savepoint rollback."""


async def _snapshot_regions(executor: pgd.Pool | pgd.Transaction) -> dict[str, str]:
    rows = await executor.all(pgd.select(Region).order_by(Region.code.asc()))
    return {r.code: r.name for r in rows}


def test_tx_savepoint_pipeline_stateful_machine(dorm_db: TestDB) -> None:
    """Fuzz interleaved tx, nested savepoint, pipeline, and on_commit ops against a dict oracle."""
    dsn = dorm_db.dsn
    assert dsn is not None
    pool_mode = dorm_db.pool_mode

    with asyncio.Runner() as runner:
        pool = runner.run(pgd.Pool.connect(dsn, max_size=2, pool_mode=pool_mode))
        try:

            class _TxPipelineMachine(RuleBasedStateMachine):
                def __init__(self) -> None:
                    super().__init__()
                    runner.run(
                        pool.execute(pgd.delete(Region).allow_full_table(reason="state_machine"))
                    )
                    self.committed: dict[str, str] = {}
                    self.tx_cm: Any = None
                    self.tx: pgd.Transaction | None = None
                    self.sp_cms: list[Any] = []
                    self.tx_stack: list[dict[str, str]] = []
                    self.cb_stack: list[list[str]] = []
                    self.expected_fired: list[str] = []
                    self.actual_fired: list[str] = []
                    self.cb_seq = 0

                def _cur(self) -> dict[str, str]:
                    return self.tx_stack[-1] if self.tx_stack else self.committed

                @precondition(lambda self: self.tx is None)
                @rule()
                def begin_tx(self) -> None:
                    cm = pool.transaction()
                    self.tx = runner.run(cm.__aenter__())
                    self.tx_cm = cm
                    self.tx_stack = [dict(self.committed)]
                    self.cb_stack = [[]]

                @precondition(lambda self: self.tx is not None and len(self.sp_cms) < 3)
                @rule()
                def enter_savepoint(self) -> None:
                    assert self.tx is not None
                    cm = self.tx.savepoint()
                    runner.run(cm.__aenter__())
                    self.sp_cms.append(cm)
                    self.tx_stack.append(dict(self.tx_stack[-1]))
                    self.cb_stack.append([])

                @precondition(lambda self: self.tx is not None and bool(self.sp_cms))
                @rule()
                def release_savepoint(self) -> None:
                    cm = self.sp_cms.pop()
                    runner.run(cm.__aexit__(None, None, None))
                    child_state = self.tx_stack.pop()
                    child_cbs = self.cb_stack.pop()
                    self.tx_stack[-1] = child_state
                    self.cb_stack[-1].extend(child_cbs)

                @precondition(lambda self: self.tx is not None and bool(self.sp_cms))
                @rule()
                def rollback_savepoint(self) -> None:
                    cm = self.sp_cms.pop()
                    err = _AbortSentinelError("sp_rollback")
                    runner.run(cm.__aexit__(_AbortSentinelError, err, None))
                    self.tx_stack.pop()
                    self.cb_stack.pop()

                @precondition(lambda self: self.tx is not None and not self.sp_cms)
                @rule()
                def commit_tx(self) -> None:
                    cm = self.tx_cm
                    self.tx_cm = None
                    self.tx = None
                    runner.run(cm.__aexit__(None, None, None))
                    self.committed = self.tx_stack.pop()
                    self.expected_fired.extend(self.cb_stack.pop())

                @precondition(lambda self: self.tx is not None and not self.sp_cms)
                @rule()
                def rollback_tx(self) -> None:
                    cm = self.tx_cm
                    self.tx_cm = None
                    self.tx = None
                    err = _AbortSentinelError("tx_rollback")
                    runner.run(cm.__aexit__(_AbortSentinelError, err, None))
                    self.tx_stack.clear()
                    self.cb_stack.clear()

                @precondition(lambda self: self.tx is not None)
                @rule(is_async=st.booleans())
                def register_on_commit(self, is_async: bool) -> None:
                    assert self.tx is not None
                    self.cb_seq += 1
                    tag = f"cb-{self.cb_seq}"
                    if is_async:

                        async def _async_cb(t: str = tag) -> None:
                            await asyncio.sleep(0)
                            self.actual_fired.append(t)

                        self.tx.on_commit(_async_cb)
                    else:
                        self.tx.on_commit(lambda t=tag: self.actual_fired.append(t))
                    self.cb_stack[-1].append(tag)

                @rule(code=_CODE_ST, name=_NAME_ST)
                def insert_or_update(self, code: str, name: str) -> None:
                    cur = self._cur()
                    if code not in cur:
                        row = Region(code=code, name=name)
                        inserted = (
                            runner.run(self.tx.insert(row))
                            if self.tx is not None
                            else runner.run(pool.insert(row))
                        )
                        assert inserted.code == code
                        assert inserted.name == name
                        cur[code] = name
                    else:
                        if self.tx is not None:
                            updated = runner.run(
                                self.tx.one(
                                    pgd.update(Region)
                                    .set(name=name)
                                    .where(Region.code == code)
                                    .returning(Region)
                                )
                            )
                        else:
                            updated = runner.run(
                                pool.update(code, pgd.Patch(Region, name=name), by=Region.code)
                            )
                        assert updated.name == name
                        cur[code] = name

                @precondition(lambda self: bool(self._cur()))
                @rule(code=_CODE_ST)
                def delete_row(self, code: str) -> None:
                    cur = self._cur()
                    deleted = (
                        runner.run(self.tx.delete(Region.code, code))
                        if self.tx is not None
                        else runner.run(pool.delete(Region.code, code))
                    )
                    if code in cur:
                        assert deleted is True
                        del cur[code]
                    else:
                        assert deleted is False

                @precondition(lambda self: self.tx is not None and bool(self._cur()))
                @rule(via_pipeline=st.booleans())
                def duplicate_error_isolated_in_savepoint(self, via_pipeline: bool) -> None:
                    assert self.tx is not None
                    existing_code = next(iter(self._cur()))
                    tx = self.tx

                    async def _trigger_dup() -> None:
                        async with tx.savepoint():
                            tx.on_commit(lambda: self.actual_fired.append("NEVER"))
                            if via_pipeline:
                                async with tx.pipeline() as pipe:
                                    pipe.add(
                                        pgd.insert(Region).values(
                                            Region(code="TMP-RB", name="RolledBack")
                                        )
                                    )
                                    pipe.add(
                                        pgd.insert(Region).values(
                                            Region(code=existing_code, name="DupBoom")
                                        )
                                    )
                            else:
                                await tx.insert(Region(code=existing_code, name="DupBoom"))

                    with pytest.raises(pgd.errors.UniqueViolationError):
                        runner.run(_trigger_dup())

                @precondition(lambda self: self.tx is not None and not self.sp_cms)
                @rule(code=_CODE_ST, name=_NAME_ST)
                def commit_tx_via_fused_pipeline(self, code: str, name: str) -> None:
                    assert self.tx is not None
                    cm = self.tx_cm
                    tx = self.tx
                    self.tx_cm = None
                    self.tx = None

                    async def _fused_commit() -> str:
                        stmt = (
                            pgd.insert(Region)
                            .values(Region(code=code, name=name))
                            .on_conflict_do_update(Region.code, name=name)
                            .returning(Region.name)
                        )
                        async with tx.pipeline(commit=True) as pipe:
                            h_up = pipe.add(stmt)
                        with pytest.raises(RuntimeError, match="already committed"):
                            await tx.all(pgd.select(Region))
                        await cm.__aexit__(None, None, None)
                        return str(h_up.one()[0])

                    got_name = runner.run(_fused_commit())
                    assert got_name == name
                    final_state = self.tx_stack.pop()
                    final_state[code] = name
                    self.committed = final_state
                    self.expected_fired.extend(self.cb_stack.pop())

                @rule(code=_CODE_ST, name=_NAME_ST)
                def pipelined_upsert_and_read(self, code: str, name: str) -> None:
                    cur = self._cur()
                    tx = self.tx

                    async def _run_pipe() -> tuple[str, int]:
                        stmt = (
                            pgd.insert(Region)
                            .values(Region(code=code, name=name))
                            .on_conflict_do_update(Region.code, name=name)
                            .returning(Region.name)
                        )
                        cnt_q = pgd.select(Region).columns(pgd.fn.count())
                        if tx is not None:
                            async with tx.pipeline() as pipe:
                                h_up = pipe.add(stmt)
                                h_cnt = pipe.scalar(cnt_q)
                            cnt_val = h_cnt.scalar()
                            assert isinstance(cnt_val, int)
                            return str(h_up.one()[0]), cnt_val
                        async with assert_wire(pool, rtts=1), pool.pipeline() as pipe:
                            h_up = pipe.add(stmt)
                            h_cnt = pipe.scalar(cnt_q)
                        cnt_val = h_cnt.scalar()
                        assert isinstance(cnt_val, int)
                        return str(h_up.one()[0]), cnt_val

                    got_name, got_cnt = runner.run(_run_pipe())
                    cur[code] = name
                    assert got_name == name
                    assert got_cnt == len(cur)

                @invariant()
                def db_and_callbacks_match_model(self) -> None:
                    assert self.actual_fired == self.expected_fired
                    if self.tx is not None:
                        in_tx_rows = runner.run(_snapshot_regions(self.tx))
                        assert in_tx_rows == self.tx_stack[-1]
                        outside_rows = runner.run(_snapshot_regions(pool))
                        assert outside_rows == self.committed
                    else:
                        outside_rows = runner.run(_snapshot_regions(pool))
                        assert outside_rows == self.committed

                def teardown(self) -> None:
                    err = _AbortSentinelError("teardown")
                    while self.sp_cms:
                        cm = self.sp_cms.pop()
                        runner.run(cm.__aexit__(_AbortSentinelError, err, None))
                    if self.tx_cm is not None:
                        cm = self.tx_cm
                        self.tx_cm = None
                        self.tx = None
                        runner.run(cm.__aexit__(_AbortSentinelError, err, None))
                    runner.run(
                        pool.execute(pgd.delete(Region).allow_full_table(reason="state_machine"))
                    )

            run_state_machine_as_test(
                _TxPipelineMachine,
                settings=settings(
                    max_examples=15,
                    stateful_step_count=12,
                    deadline=None,
                ),
            )
            assert pool.stats().connections_in_use == 0
        finally:
            runner.run(pool.close())
