"""Bounded concurrency, timeouts and retries for outbound provider calls.

Every model call in the system goes through `ProviderGate.call`, which gives
three guarantees:

1. At most `MAX_CONCURRENT_PROVIDER_CALLS` calls are in flight process-wide
   (an asyncio.Semaphore). The gate *measures* in-flight and peak counts.
2. Each attempt has a hard deadline (asyncio.timeout); a hung provider becomes
   a ProviderTimeoutError instead of a stuck job.
3. Transient errors are retried with capped exponential backoff + jitter, at most
   `PROVIDER_MAX_ATTEMPTS` attempts. Permanent errors propagate immediately.
   Backoff sleeps happen *outside* the semaphore, so a job waiting to retry never
   holds a slot another job could use.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TypeVar

from app.core.errors import ProviderTimeoutError, TransientError

log = logging.getLogger(__name__)
T = TypeVar("T")

OnRetry = Callable[[int, TransientError, float], Awaitable[None]]
OnAttempt = Callable[[int], Awaitable[None]]


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int
    base_delay_s: float
    max_delay_s: float

    def delay_for(self, attempt: int, retry_after_s: float | None = None) -> float:
        """Backoff before attempt `attempt + 1`. Full jitter in [50%, 100%] of the capped exponential."""
        exp = min(self.max_delay_s, self.base_delay_s * (2 ** (attempt - 1)))
        delay = exp * random.uniform(0.5, 1.0)
        if retry_after_s:
            delay = max(delay, min(retry_after_s, self.max_delay_s * 4))
        return delay


async def call_with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    policy: RetryPolicy,
    on_attempt: OnAttempt | None = None,
    on_retry: OnRetry | None = None,
) -> T:
    """Generic bounded-retry loop (used for provider calls and image fetches)."""
    for attempt in range(1, policy.max_attempts + 1):
        if on_attempt:
            await on_attempt(attempt)
        try:
            return await fn()
        except TransientError as err:
            if attempt >= policy.max_attempts:
                raise
            delay = policy.delay_for(attempt, getattr(err, "retry_after_s", None))
            log.info("transient failure (attempt %s/%s), retrying in %.2fs: %s",
                     attempt, policy.max_attempts, delay, err.detail or err.user_message)
            if on_retry:
                await on_retry(attempt, err, delay)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


class ProviderGate:
    def __init__(self, *, max_concurrent: int, policy: RetryPolicy):
        self.max_concurrent = max_concurrent
        self.policy = policy
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self.in_flight = 0
        self.peak_in_flight = 0
        self.calls_started = 0
        self.timeouts = 0
        self.waiting = 0

    @asynccontextmanager
    async def _slot(self):
        self.waiting += 1
        try:
            await self._semaphore.acquire()
        finally:
            self.waiting -= 1
        self.in_flight += 1
        self.calls_started += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        try:
            yield
        finally:
            self.in_flight -= 1
            self._semaphore.release()

    def reset_peak(self) -> None:
        self.peak_in_flight = self.in_flight

    async def call(
        self,
        fn: Callable[[], Awaitable[T]],
        *,
        timeout_s: float,
        label: str,
        on_attempt: OnAttempt | None = None,
        on_retry: OnRetry | None = None,
    ) -> T:
        async def one_attempt() -> T:
            async with self._slot():
                try:
                    async with asyncio.timeout(timeout_s):
                        return await fn()
                except TimeoutError as exc:
                    self.timeouts += 1
                    raise ProviderTimeoutError(
                        "The AI provider did not respond in time.",
                        detail=f"{label} exceeded {timeout_s:.1f}s",
                    ) from exc

        return await call_with_retry(one_attempt, policy=self.policy, on_attempt=on_attempt, on_retry=on_retry)
