import asyncio
import time
from collections import deque
from dataclasses import dataclass
from typing import Protocol

from .config import RateLimitConfig


@dataclass(frozen=True)
class Bucket:
    key: str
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


class RateLimiter(Protocol):
    async def check(self, buckets: list[Bucket]) -> Decision: ...


class InMemorySlidingWindowLimiter:
    # One instance is intended for one event loop in one process.
    def __init__(self, config: RateLimitConfig):
        self.config = config
        self._events: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    def _prune(self, events: deque[float], now: float) -> None:
        cutoff = now - self.config.window_seconds
        while events and events[0] <= cutoff:
            events.popleft()

    async def check(self, buckets: list[Bucket]) -> Decision:
        now = time.monotonic()
        window = self.config.window_seconds
        async with self._lock:
            current: dict[str, deque[float]] = {}
            for bucket in buckets:
                events = self._events.get(bucket.key, deque())
                self._prune(events, now)
                current[bucket.key] = events

            rejected = [
                (bucket, current[bucket.key])
                for bucket in buckets
                if len(current[bucket.key]) >= bucket.limit
            ]
            if rejected:
                # All rejected buckets must have room, so wait for the latest expiry.
                bucket, events = max(
                    rejected, key=lambda pair: pair[1][0] + window
                )
                wait = max(0.0, events[0] + window - now)
                seconds = max(1, int(wait + 0.999))
                return Decision(
                    allowed=False, limit=bucket.limit, remaining=0,
                    retry_after=seconds, reset_after=seconds, policy=bucket.policy
                )

            new_keys = [key for key in current if key not in self._events]
            if len(self._events) + len(new_keys) > self.config.max_tracked_keys:
                expired = [
                    key for key, events in self._events.items()
                    if not events or events[-1] <= now - window
                ]
                for key in expired:
                    self._events.pop(key, None)
                new_keys = [key for key in current if key not in self._events]
                if len(self._events) + len(new_keys) > self.config.max_tracked_keys:
                    return Decision(allowed=False, capacity_exhausted=True)

            for bucket in buckets:
                self._events.setdefault(bucket.key, deque()).append(now)

            limiting = min(
                buckets,
                key=lambda b: len(self._events[b.key]) / b.limit
            )
            remaining = max(0, limiting.limit - len(self._events[limiting.key]))
            oldest = self._events[limiting.key][0]
            reset_after = max(1, int((oldest + window - now) + 0.999))
            return Decision(
                allowed=True, limit=limiting.limit, remaining=remaining,
                reset_after=reset_after, policy=limiting.policy
            )
