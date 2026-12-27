"""Retryable PostgreSQL transaction loop with exponential backoff and commit safety."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager

from pgdorm.runtime._primitives import (
    OnCommitError,
    RetryablePgError,
    RetryPolicy,
    duration_to_seconds,
)


def _backoff_seconds(attempt: int, base_delay: float, max_delay: float) -> float:
    if base_delay <= 0.0:
        return 0.0
    raw = base_delay * (2**attempt)
    return min(max_delay, raw) if max_delay > 0.0 else raw


async def _sleep_backoff(attempt: int, base_delay: float, max_delay: float) -> None:
    delay = _backoff_seconds(attempt, base_delay, max_delay)
    if delay > 0.0:
        await asyncio.sleep(delay)


async def run_retry_transaction[TxT, R](
    tx_factory: Callable[[], AbstractAsyncContextManager[TxT]],
    fn: Callable[[TxT], Awaitable[R]],
    *,
    retry: RetryPolicy | None = None,
) -> R:
    """Execute `fn(tx)` inside a transaction, retrying ONLY pre-commit RetryablePgError."""
    if retry is not None and not isinstance(retry, RetryPolicy):
        raise TypeError(f"retry must be a RetryPolicy instance, got {type(retry).__name__}")
    policy = retry or RetryPolicy()
    base_delay = duration_to_seconds(policy.base_delay) or 0.0
    max_delay = duration_to_seconds(policy.max_delay) or 0.0

    for attempt in range(policy.max_attempts):
        try:
            async with tx_factory() as tx:
                return await fn(tx)
        except OnCommitError:
            raise
        except RetryablePgError:
            if attempt + 1 >= policy.max_attempts:
                raise
            await _sleep_backoff(attempt, base_delay, max_delay)
    raise AssertionError("unreachable")  # pragma: no cover
