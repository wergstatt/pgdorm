"""Shared retryable transaction execution (`40001` / `40P01` exponential backoff)."""

import asyncio
import random
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import timedelta
from typing import cast

from pgdorm._pgdorm import RetryablePgError
from pgdorm.runtime._exec._exec_helpers import validate_retry_args
from pgdorm.runtime._exec._tx import ReadTransaction, Transaction


@dataclass(frozen=True, kw_only=True, slots=True)
class RetryPolicy:
    """Retry and exponential-backoff configuration for `retry_transaction(...)`."""

    max_attempts: int = 3
    base_delay: float | timedelta = 0.05
    max_delay: float | timedelta = 1.0

    def __post_init__(self) -> None:
        validate_retry_args(self.max_attempts, self.base_delay, self.max_delay)


_DEFAULT_RETRY = RetryPolicy()


async def run_retry_transaction[R](
    open_tx: Callable[[], AbstractAsyncContextManager[ReadTransaction]],
    fn: Callable[[ReadTransaction], Awaitable[R]] | Callable[[Transaction], Awaitable[R]],
    *,
    retry: RetryPolicy = _DEFAULT_RETRY,
) -> R:
    """Execute `fn(tx)` inside `open_tx()`, retrying `RetryablePgError` with decorrelated jitter."""
    if not isinstance(retry, RetryPolicy):
        raise TypeError(f"retry must be a RetryPolicy instance, got {type(retry).__name__}")
    base_s, max_s = validate_retry_args(retry.max_attempts, retry.base_delay, retry.max_delay)
    # typing-boundary: caller overloads correlate read_only bool with tx callback type
    cb = cast(Callable[[ReadTransaction], Awaitable[R]], fn)
    for attempt in range(1, retry.max_attempts + 1):
        tx: ReadTransaction | None = None
        try:
            async with open_tx() as tx:
                return await cb(tx)
        except RetryablePgError:
            if (tx is not None and tx._committed) or attempt == retry.max_attempts:
                raise
            if base_s > 0 and max_s > 0:
                cap = min(max_s, base_s * (2 ** (attempt - 1)))
                await asyncio.sleep(random.uniform(0.0, cap))  # noqa: S311 — backoff jitter
    raise AssertionError("unreachable")  # pragma: no cover - max_attempts >= 1 always exits loop
