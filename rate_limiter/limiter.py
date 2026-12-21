"""Atomic exact sliding-window checks for a single process/event loop."""

import asyncio
import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .config import RateLimitConfig

BucketKey = str | tuple[str, ...]


@dataclass(frozen=True)
class Bucket:
    key: BucketKey
    limit: int
    policy: str


@dataclass(frozen=True)
class Decision:
    allowed: bool
    limit: int | None = None
    remaining: int | None = None
    retry_after: int | None = None
    reset_after: int | None = None
    policy: str | None = None
    capacity_exhausted: bool = False
    violated_policies: tuple[str, ...] = ()


class RateLimiter(Protocol):
    config: RateLimitConfig

    async def check(self, buckets: list[Bucket]) -> Decision: ...


@dataclass(frozen=True)
class LimiterStats:
    allowed: int
    rate_limited: int
    capacity_rejected: int
    tracked_keys: int
    tracked_events: int


class InMemorySlidingWindowLimiter:
    """State is private to one worker. No I/O or handler execution under the lock."""

    def __init__(
        self, config: RateLimitConfig, *, clock: Callable[[], float] = time.monotonic
    ):
        self.config = config
        self._clock = clock
        self._events: dict[BucketKey, deque[float]] = {}
        self._event_count = 0
        self._lock = asyncio.Lock()
        self._next_cleanup = float("-inf")
        self._allowed = 0
        self._rate_limited = 0
        self._capacity_rejected = 0

    def _prune(self, events: deque[float], cutoff: float) -> None:
        while events and events[0] <= cutoff:
            events.popleft()
            self._event_count -= 1

    def _cleanup(self, now: float, cutoff: float) -> None:
        # Lazy, bounded sweep. Idle keys disappear after a later request.
        if now < self._next_cleanup:
            return
        for key, events in list(self._events.items()):
            self._prune(events, cutoff)
            if not events:
                del self._events[key]
        self._next_cleanup = now + self.config.cleanup_interval_seconds

    async def stats(self) -> LimiterStats:
        """Low-cardinality aggregate counters, suitable for a metrics adapter."""
        async with self._lock:
            return LimiterStats(
                self._allowed, self._rate_limited, self._capacity_rejected,
                len(self._events), self._event_count
            )

    async def check(self, buckets: list[Bucket]) -> Decision:
        if not buckets or any(b.limit <= 0 for b in buckets):
            raise ValueError("at least one positive-limit bucket is required")
        if len({b.key for b in buckets}) != len(buckets):
            raise ValueError("bucket keys must be unique")

        window = self.config.window_seconds
        async with self._lock:
            # Read inside the lock: deque insertion order must follow admission time.
            now = self._clock()
            cutoff = now - window
            self._cleanup(now, cutoff)

            current: dict[BucketKey, deque[float]] = {}
            for bucket in buckets:
                events = self._events.get(bucket.key)
                if events is not None:
                    self._prune(events, cutoff)
                    if not events:
                        del self._events[bucket.key]
                current[bucket.key] = events if events is not None else deque()

            blocked = [b for b in buckets if len(current[b.key]) >= b.limit]
            if blocked:
                # If a policy was lowered, more than one event may need to expire.
                def ready_at(b: Bucket) -> float:
                    events = current[b.key]
                    return events[len(events) - b.limit] + window

                binding = max(blocked, key=ready_at)
                seconds = max(1, math.ceil(ready_at(binding) - now))
                self._rate_limited += 1
                return Decision(
                    allowed=False, limit=binding.limit, remaining=0,
                    retry_after=seconds, reset_after=seconds, policy=binding.policy,
                    violated_policies=tuple(b.policy for b in blocked)
                )

            new_keys = sum(key not in self._events for key in current)
            if (
                len(self._events) + new_keys > self.config.max_tracked_keys
                or self._event_count + len(buckets) > self.config.max_tracked_events
            ):
                # Fail closed rather than silently dropping live quota history.
                # Retry-After is advisory; the next sweep may not free enough space.
                self._capacity_rejected += 1
                return Decision(
                    allowed=False, capacity_exhausted=True,
                    retry_after=max(1, math.ceil(self._next_cleanup - now))
                )

            for bucket in buckets:
                events = current[bucket.key]
                events.append(now)
                self._events[bucket.key] = events
                self._event_count += 1
            self._allowed += 1

            # Absolute headroom = additional identical requests that can fit.
            # Preserve input order on ties (organization bucket first).
            binding = min(buckets, key=lambda b: b.limit - len(current[b.key]))
            events = current[binding.key]
            return Decision(
                allowed=True, limit=binding.limit,
                remaining=binding.limit - len(events),
                reset_after=max(1, math.ceil(events[0] + window - now)),
                policy=binding.policy
            )
