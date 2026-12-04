"""LangGraph `BaseCheckpointSaver` backed by typed `pgdorm` tables."""

from collections import defaultdict
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)

import pgdorm as pg


# --- doc:models ---
class LgCheckpoint(pg.Table):
    lg_checkpoint_id: pg.Col[int] = pg.pk(default=pg.identity())
    thread_id: pg.Col[str]
    checkpoint_ns: pg.Col[str]
    checkpoint_id: pg.Col[str]
    parent_checkpoint_id: pg.Col[str | None] = pg.col(default=None)
    checkpoint_type: pg.Col[str]
    checkpoint_blob: pg.Col[bytes]
    metadata_type: pg.Col[str]
    metadata_blob: pg.Col[bytes]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.thread_id, cls.checkpoint_ns, cls.checkpoint_id),)


class LgCheckpointBlob(pg.Table):
    lg_checkpoint_blob_id: pg.Col[int] = pg.pk(default=pg.identity())
    thread_id: pg.Col[str]
    checkpoint_ns: pg.Col[str]
    channel: pg.Col[str]
    version: pg.Col[str]
    blob_type: pg.Col[str]
    blob_data: pg.Col[bytes]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.thread_id, cls.checkpoint_ns, cls.channel, cls.version),)


class LgCheckpointWrite(pg.Table):
    lg_checkpoint_write_id: pg.Col[int] = pg.pk(default=pg.identity())
    thread_id: pg.Col[str]
    checkpoint_ns: pg.Col[str]
    checkpoint_id: pg.Col[str]
    task_id: pg.Col[str]
    idx: pg.Col[int]
    channel: pg.Col[str]
    value_type: pg.Col[str]
    value_blob: pg.Col[bytes]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.thread_id, cls.checkpoint_ns, cls.checkpoint_id, cls.task_id, cls.idx),
        )


# --- /doc:models ---


class PgdormCheckpointSaver(BaseCheckpointSaver[str]):
    """Async LangGraph checkpointer powered by `pgdorm`."""

    def __init__(self, pool: pg.Pool) -> None:
        super().__init__()
        self._pool = pool
        self.calls: list[str] = []

    async def setup(self) -> None:
        await self._pool.create_all(LgCheckpoint, LgCheckpointBlob, LgCheckpointWrite)

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        self.calls.append("aput")
        cfg = config["configurable"]
        thread_id = str(cfg["thread_id"])
        ns = str(cfg.get("checkpoint_ns", ""))
        parent_id = cfg.get("checkpoint_id")
        cp_id = str(checkpoint["id"])

        channel_values = checkpoint.get("channel_values", {})
        blob_rows: list[LgCheckpointBlob] = []
        for channel, version in new_versions.items():
            if channel in channel_values:
                b_type, b_data = self.serde.dumps_typed(channel_values[channel])
            else:
                b_type, b_data = "empty", b""
            blob_rows.append(
                LgCheckpointBlob(
                    thread_id=thread_id,
                    checkpoint_ns=ns,
                    channel=channel,
                    version=str(version),
                    blob_type=b_type,
                    blob_data=b_data,
                )
            )

        cp_without_blobs: dict[str, Any] = {**checkpoint, "channel_values": {}}
        cp_type, cp_blob = self.serde.dumps_typed(cp_without_blobs)
        meta_type, meta_blob = self.serde.dumps_typed(metadata)
        row = LgCheckpoint(
            thread_id=thread_id,
            checkpoint_ns=ns,
            checkpoint_id=cp_id,
            parent_checkpoint_id=str(parent_id) if parent_id is not None else None,
            checkpoint_type=cp_type,
            checkpoint_blob=cp_blob,
            metadata_type=meta_type,
            metadata_blob=meta_blob,
        )

        # Fuse lazy BEGIN + UNNEST blob batch + composite-PK upsert + COMMIT into 1 RTT.
        # --- doc:aput_pipeline ---
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            if blob_rows:
                pipe.add(pg.insert_many(LgCheckpointBlob, blob_rows).on_conflict_do_nothing())
            pipe.add(
                pg.insert(LgCheckpoint)
                .values(row)
                .on_conflict_do_update(
                    LgCheckpoint.thread_id,
                    LgCheckpoint.checkpoint_ns,
                    LgCheckpoint.checkpoint_id,
                    checkpoint_type=cp_type,
                    checkpoint_blob=cp_blob,
                    metadata_type=meta_type,
                    metadata_blob=meta_blob,
                )
            )
        # --- /doc:aput_pipeline ---

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": ns,
                "checkpoint_id": cp_id,
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        _ = task_path
        self.calls.append("aput_writes")
        if not writes:
            return
        cfg = config["configurable"]
        thread_id = str(cfg["thread_id"])
        ns = str(cfg.get("checkpoint_ns", ""))
        cp_id = str(cfg["checkpoint_id"])
        rows = []
        for idx, (channel, value) in enumerate(writes):
            v_type, v_blob = self.serde.dumps_typed(value)
            rows.append(
                LgCheckpointWrite(
                    thread_id=thread_id,
                    checkpoint_ns=ns,
                    checkpoint_id=cp_id,
                    task_id=task_id,
                    idx=idx,
                    channel=channel,
                    value_type=v_type,
                    value_blob=v_blob,
                )
            )
        await self._pool.execute(pg.insert_many(LgCheckpointWrite, rows).on_conflict_do_nothing())

    def _assemble_tuple(
        self,
        row: LgCheckpoint,
        blobs: Sequence[LgCheckpointBlob],
        writes: Sequence[LgCheckpointWrite],
    ) -> CheckpointTuple:
        checkpoint: Checkpoint = self.serde.loads_typed((row.checkpoint_type, row.checkpoint_blob))
        blob_index = {(b.channel, b.version): b for b in blobs}
        rehydrated: dict[str, Any] = {}
        for channel, version in checkpoint.get("channel_versions", {}).items():
            blob = blob_index.get((channel, str(version)))
            if blob is not None and blob.blob_type != "empty":
                rehydrated[channel] = self.serde.loads_typed((blob.blob_type, blob.blob_data))
        checkpoint["channel_values"] = rehydrated

        pending = [
            (w.task_id, w.channel, self.serde.loads_typed((w.value_type, w.value_blob)))
            for w in writes
        ]
        metadata: CheckpointMetadata = self.serde.loads_typed(
            (row.metadata_type, row.metadata_blob)
        )
        parent_cfg: RunnableConfig | None = (
            {
                "configurable": {
                    "thread_id": row.thread_id,
                    "checkpoint_ns": row.checkpoint_ns,
                    "checkpoint_id": row.parent_checkpoint_id,
                }
            }
            if row.parent_checkpoint_id is not None
            else None
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": row.thread_id,
                    "checkpoint_ns": row.checkpoint_ns,
                    "checkpoint_id": row.checkpoint_id,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_cfg,
            pending_writes=pending,
        )

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        self.calls.append("aget_tuple")
        cfg = config["configurable"]
        thread_id = str(cfg["thread_id"])
        ns = str(cfg.get("checkpoint_ns", ""))
        cp_id = cfg.get("checkpoint_id")

        if cp_id is not None:
            cp_id_str = str(cp_id)
            # 1-RTT pipelined resume: checkpoint + channel blobs + pending writes.
            async with self._pool.pipeline() as pipe:
                cp_h = pipe.add(
                    pg.select(LgCheckpoint).where(
                        (LgCheckpoint.thread_id == thread_id)
                        & (LgCheckpoint.checkpoint_ns == ns)
                        & (LgCheckpoint.checkpoint_id == cp_id_str)
                    )
                )
                blobs_h = pipe.add(
                    pg.select(LgCheckpointBlob).where(
                        (LgCheckpointBlob.thread_id == thread_id)
                        & (LgCheckpointBlob.checkpoint_ns == ns)
                    )
                )
                writes_h = pipe.add(
                    pg.select(LgCheckpointWrite)
                    .where(
                        (LgCheckpointWrite.thread_id == thread_id)
                        & (LgCheckpointWrite.checkpoint_ns == ns)
                        & (LgCheckpointWrite.checkpoint_id == cp_id_str)
                    )
                    .order_by(LgCheckpointWrite.idx.asc())
                )
            rows = cp_h.all()
            if not rows:
                return None
            return self._assemble_tuple(rows[0], blobs_h.all(), writes_h.all())

        async with self._pool.pipeline() as pipe:
            cp_h = pipe.add(
                pg.select(LgCheckpoint)
                .where((LgCheckpoint.thread_id == thread_id) & (LgCheckpoint.checkpoint_ns == ns))
                .order_by(LgCheckpoint.checkpoint_id.desc())
                .limit(1)
            )
            blobs_h = pipe.add(
                pg.select(LgCheckpointBlob).where(
                    (LgCheckpointBlob.thread_id == thread_id)
                    & (LgCheckpointBlob.checkpoint_ns == ns)
                )
            )
        rows = cp_h.all()
        if not rows:
            return None
        row = rows[0]
        writes = await self._pool.all(
            pg.select(LgCheckpointWrite)
            .where(
                (LgCheckpointWrite.thread_id == row.thread_id)
                & (LgCheckpointWrite.checkpoint_ns == row.checkpoint_ns)
                & (LgCheckpointWrite.checkpoint_id == row.checkpoint_id)
            )
            .order_by(LgCheckpointWrite.idx.asc())
        )
        return self._assemble_tuple(row, blobs_h.all(), writes)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: Mapping[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        _ = filter
        self.calls.append("alist")
        q = pg.select(LgCheckpoint)
        if config is not None:
            cfg = config["configurable"]
            q = q.where(
                (LgCheckpoint.thread_id == str(cfg["thread_id"]))
                & (LgCheckpoint.checkpoint_ns == str(cfg.get("checkpoint_ns", "")))
            )
        if before is not None and "checkpoint_id" in before["configurable"]:
            q = q.where(LgCheckpoint.checkpoint_id < str(before["configurable"]["checkpoint_id"]))
        q = q.order_by(LgCheckpoint.checkpoint_id.desc())
        if limit is not None:
            q = q.limit(limit)

        # --- doc:alist_pipeline ---
        rows = await self._pool.all(q)
        if not rows:
            return

        # Zero-N+1: bulk-fetch all channel blobs and pending writes in 1 pipelined wave.
        thread_ids = list({r.thread_id for r in rows})
        cp_ids = [r.checkpoint_id for r in rows]
        async with self._pool.pipeline() as pipe:
            blobs_h = pipe.add(
                pg.select(LgCheckpointBlob).where(LgCheckpointBlob.thread_id.in_any(thread_ids))
            )
            writes_h = pipe.add(
                pg.select(LgCheckpointWrite)
                .where(LgCheckpointWrite.checkpoint_id.in_any(cp_ids))
                .order_by(LgCheckpointWrite.idx.asc())
            )
        # --- /doc:alist_pipeline ---

        blobs_by_ns: dict[tuple[str, str], list[LgCheckpointBlob]] = defaultdict(list)
        for blob in blobs_h.all():
            blobs_by_ns[(blob.thread_id, blob.checkpoint_ns)].append(blob)

        writes_by_cp: dict[tuple[str, str, str], list[LgCheckpointWrite]] = defaultdict(list)
        for write in writes_h.all():
            writes_by_cp[(write.thread_id, write.checkpoint_ns, write.checkpoint_id)].append(write)

        for row in rows:
            yield self._assemble_tuple(
                row,
                blobs_by_ns[(row.thread_id, row.checkpoint_ns)],
                writes_by_cp[(row.thread_id, row.checkpoint_ns, row.checkpoint_id)],
            )
