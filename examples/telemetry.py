"""Bounded, server-side telemetry for the opt-in localhost demonstration only."""

import math
import time
from collections import Counter, deque
from dataclasses import asdict, dataclass

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rate_limiter.limiter import Decision

DEMO_ORGS = ("demo-premium", "demo-standard", "demo-standard-2")
CONTROL_PATHS = frozenset({"/health", "/demo", "/demo/telemetry"})


@dataclass(frozen=True)
class Event:
    timestamp: float
    org: str
    method: str
    status: int
    policy: str | None
    remaining: int | None
    retry_after: int | None
    limiter_ms: float | None
    response_ms: float
    admitted: bool
    rejected: bool


class DemoTelemetry:
    """Fixed-cardinality totals, bounded recent observations, one event loop."""

    def __init__(self, max_events: int = 2000):
        self._events: deque[Event] = deque(maxlen=max_events)
        self._counts = {org: Counter() for org in (*DEMO_ORGS, "unidentified")}

    def record(self, event: Event) -> None:
        self._events.append(event)
        counts = self._counts[event.org]
        counts["requests"] += 1
        counts["admitted"] += int(event.admitted)
        counts["rate_limited"] += int(event.rejected)
        counts["http_2xx"] += int(200 <= event.status < 300)
        counts["other"] += int(not event.admitted and not event.rejected)

    def snapshot(self) -> dict:
        now = time.time()
        events = list(self._events)
        seconds = int(now)
        recent = [event for event in events if event.timestamp > now - 60]
        timeline = {
            second: {"second": second, "admitted": 0, "rate_limited": 0, "other": 0}
            for second in range(seconds - 59, seconds + 1)
        }
        for event in recent:
            bucket = timeline.get(int(event.timestamp))
            if bucket is not None:
                key = "admitted" if event.admitted else "rate_limited" if event.rejected else "other"
                bucket[key] += 1

        def p95(field: str) -> float | None:
            values = sorted(
                value for event in recent if (value := getattr(event, field)) is not None
            )
            return round(values[math.ceil(0.95 * len(values)) - 1], 3) if values else None

        metrics = ("requests", "admitted", "rate_limited", "http_2xx", "other")
        by_org = [
            {
                "org": org,
                **{key: counts[key] for key in metrics},
                "last_60s": sum(event.org == org for event in recent),
            }
            for org, counts in self._counts.items()
        ]
        latest = next((event for event in reversed(events) if event.rejected), None)
        return {
            "captured_at": now,
            "totals": {key: sum(row[key] for row in by_org) for key in metrics},
            "by_org": by_org,
            "timeline": list(timeline.values()),
            "recent_sample_size": len(recent),
            "retained_events": len(events),
            "sample_limit": self._events.maxlen,
            "response_p95_ms": p95("response_ms"),
            "limiter_p95_ms": p95("limiter_ms"),
            "latest_rejection": asdict(latest) if latest else None,
            "recent_events": [asdict(event) for event in reversed(events[-20:])],
        }


class DemoTelemetryMiddleware:
    """Record real outcomes, not simulated counts or client-side guesses."""

    def __init__(self, app: ASGIApp, telemetry: DemoTelemetry):
        self.app = app
        self.telemetry = telemetry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (
            scope.get("path") in CONTROL_PATHS and scope.get("method") in {"GET", "HEAD"}
        ):
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status: int | None = None

        async def capture(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            # Requests cancelled before any response are not completed HTTP observations.
            if status is not None:
                state = scope.get("state", {})
                org_id = state.get("org_id")
                org = org_id if org_id in DEMO_ORGS else "unidentified"
                observation = state.get("rate_limit_observation")
                decision: Decision | None = observation[0] if observation else None
                method = scope["method"]
                if method not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
                    method = "OTHER"
                self.telemetry.record(Event(
                    timestamp=time.time(),
                    org=org,
                    method=method,
                    status=status,
                    policy=decision.policy if decision else None,
                    remaining=decision.remaining if decision else None,
                    retry_after=decision.retry_after if decision else None,
                    limiter_ms=round(observation[1], 3) if observation else None,
                    response_ms=round((time.perf_counter() - started) * 1000, 3),
                    admitted=bool(decision and decision.allowed),
                    rejected=bool(decision and not decision.allowed and status == 429),
                ))
